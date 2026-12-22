"""Tools the Code agent uses to check its own work, and the /goal finish line.

- run_tests: finds the project's test runner (pytest, npm test, cargo, go, make) and runs it.
- check_page: opens a web page (a project file or a local URL) in headless Chromium, can click and
  type, and reports console errors, uncaught exceptions and failed requests, with a screenshot (shown
  to the user, and to the model when it can see images).
- finish_goal: marks the chat's /goal as met (or blocked) once the agent has checked it.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import glob
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import time
import uuid
from pathlib import Path

from .. import config, system
from . import Ctx, Tool, ToolResult, obj
from .code import _exec, _resolve, run_command

# ------------------------------------------------------------------ run_tests


def _detect(root: Path) -> tuple[str, str] | None:
    """(command, what it is) for the project's tests, or None."""
    pj = root / "package.json"
    if pj.exists():
        try:
            test = (json.loads(pj.read_text(encoding="utf-8")).get("scripts") or {}).get("test", "")
        except Exception:
            test = ""
        if test and "no test specified" not in test:
            runner = "pnpm" if (root / "pnpm-lock.yaml").exists() else "yarn" if (root / "yarn.lock").exists() else "npm"
            return f"{runner} test", f"the package.json test script ({test})"
    if (root / "Cargo.toml").exists():
        return "cargo test 2>&1 | tail -60", "cargo test"
    if (root / "go.mod").exists():
        return "go test ./...", "go test"
    py_tests = (list(root.glob("test_*.py")) + list(root.glob("*_test.py")) + list(root.glob("tests/**/*.py"))
                + list(root.glob("test/**/*.py")) + list(root.glob("**/tests/test_*.py"))[:5])
    pyproject = root / "pyproject.toml"
    if py_tests or (root / "pytest.ini").exists() or (pyproject.exists() and "[tool.pytest" in pyproject.read_text(encoding="utf-8", errors="ignore")):
        return "python -m pytest -q -x --no-header -p no:cacheprovider 2>&1 | tail -80", "pytest"
    mk = root / "Makefile"
    if mk.exists() and re.search(r"^test\s*:", mk.read_text(encoding="utf-8", errors="ignore"), re.M):
        return "make test", "make test"
    return None


async def run_tests(args: dict, ctx: Ctx) -> ToolResult:
    root = _resolve(ctx, args.get("path") or ".")
    if not root.is_dir():
        return ToolResult(f"{args.get('path')} isn't a folder.", error=True)
    cmd = (args.get("command") or "").strip()
    what = "your command"
    if not cmd:
        found = _detect(root)
        if not found:
            return ToolResult("No tests found (no pytest files, package.json test script, Cargo.toml, go.mod or Makefile test target). "
                              "Write tests for what you built (for Python: tests/test_<name>.py using pytest), then call run_tests again. "
                              "For a web page, use check_page.", error=True)
        cmd, what = found
    rel = os.path.relpath(root, ctx.workspace)
    bash = "bash" in system.shell()[1]
    if rel != ".":
        cmd = f"cd {json.dumps(rel)} && {cmd}" if bash else f"Set-Location {json.dumps(rel)}; {cmd}"
    if "|" in cmd and bash:  # a failing test run piped into tail must still fail
        cmd = f"set -o pipefail; {cmd}"
    res = await run_command({"command": cmd, "timeout": args.get("timeout") or 600}, ctx)
    verdict = "PASSED" if not res.error else "FAILED"
    res.text = f"Tests ({what}): {verdict}\n" + res.text
    return res


# ------------------------------------------------------------------ check_page (headless Chromium over CDP)

def find_browser() -> str | None:
    """A Chromium to drive: Settings, Playwright's download, or one on PATH."""
    cands = [config.get("browser_path") or ""]
    home = Path.home()
    cands += sorted(glob.glob(str(home / ".cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell")), reverse=True)
    cands += sorted(glob.glob(str(home / ".cache/ms-playwright/chromium-*/chrome-linux*/chrome")), reverse=True)
    local = Path(os.environ.get("LOCALAPPDATA", home / "AppData/Local"))
    cands += sorted(glob.glob(str(local / "ms-playwright/chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe")), reverse=True)
    cands += [shutil.which(n) or "" for n in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "brave-browser", "microsoft-edge")]
    if system.WINDOWS:  # Chrome, Edge and Brave in their usual folders (Edge comes with Windows)
        for base in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", ""), str(local)):
            if base:
                cands += [str(Path(base) / p) for p in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe",
                                                        "BraveSoftware/Brave-Browser/Application/brave.exe")]
    return next((c for c in cands if c and os.access(c, os.X_OK)), None)


class CDP:
    """A small Chrome DevTools Protocol client: one page, flattened session."""

    def __init__(self, ws):
        self.ws, self.n, self.waiting, self.events = ws, 0, {}, []
        self.session = None
        self.listeners: list = []
        self.reader = asyncio.ensure_future(self._read())

    async def _read(self):
        try:
            await self._messages()
        finally:  # the browser is gone: nobody gets an answer any more, so nobody should wait for one
            for fut in self.waiting.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("the browser closed"))

    async def _messages(self):
        async for raw in self.ws:
            msg = json.loads(raw)
            if "id" in msg:
                fut = self.waiting.pop(msg["id"], None)
                if fut and not fut.done():  # a caller that gave up (timed out, or its request was cancelled) has a done future
                    fut.set_result(msg)
            elif "method" in msg:
                self.events.append(msg)
                del self.events[:-500]
                for f in list(self.listeners):
                    f(msg)

    async def send(self, method: str, params: dict | None = None, timeout: float = 20, session: bool = True) -> dict:
        self.n += 1
        fut = asyncio.get_running_loop().create_future()
        self.waiting[self.n] = fut
        msg = {"id": self.n, "method": method, "params": params or {}}
        if session and self.session:
            msg["sessionId"] = self.session
        try:
            await self.ws.send(json.dumps(msg))
            r = await asyncio.wait_for(fut, timeout)
        finally:
            self.waiting.pop(msg["id"], None)
        if "error" in r:
            raise RuntimeError(f"{method}: {r['error'].get('message')}")
        return r.get("result", {})

    async def wait_for(self, method: str, timeout: float) -> bool:
        if any(e["method"] == method for e in self.events):
            return True
        ev = asyncio.Event()
        f = lambda m: m["method"] == method and ev.set()  # noqa: E731
        self.listeners.append(f)
        try:
            await asyncio.wait_for(ev.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False
        finally:
            self.listeners.remove(f)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _arg_text(a: dict) -> str:
    if "value" in a:
        return str(a["value"])
    return a.get("description") or a.get("unserializableValue") or a.get("type", "")


async def check_page(args: dict, ctx: Ctx) -> ToolResult:
    import websockets

    url = (args.get("url") or "").strip()
    path = (args.get("path") or "").strip()
    if not url and not path:
        return ToolResult("Give a url (http://localhost:…) or the path of an HTML file in the project.", error=True)
    browser = find_browser()
    if not browser:
        return ToolResult("No Chromium-based browser found. Install one (e.g. `uv pip install playwright && playwright install "
                          "chromium-headless-shell`) or set its path in Settings.", error=True)
    server = None
    if path:
        f = _resolve(ctx, path)
        if not f.exists():
            return ToolResult(f"{path} doesn't exist.", error=True)
        # serve the project over http: pages that load modules, fetch() or workers don't work from file://
        port = _free_port()
        root = ctx.workspace
        server = await asyncio.create_subprocess_exec(sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
                                                      cwd=str(root), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        url = f"http://127.0.0.1:{port}/{f.relative_to(root).as_posix()}"
        await asyncio.sleep(0.4)
    if not re.match(r"^(https?|file|data):", url):
        url = "http://" + url
    w, h = int(args.get("width") or 1280), int(args.get("height") or 800)
    profile = tempfile.mkdtemp(prefix="prism-check-")
    proc = await asyncio.create_subprocess_exec(
        browser, "--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", "--mute-audio", "--no-first-run",
        "--remote-debugging-port=0", f"--user-data-dir={profile}", f"--window-size={w},{h}", "about:blank",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE, **system.detached())
    t0 = time.time()
    console, exceptions, failed, notes = [], [], [], []
    shot_rel, eval_out, title, text = None, None, "", ""
    try:
        ws_url = None
        while time.time() - t0 < 20:
            line = await asyncio.wait_for(proc.stderr.readline(), 20)
            if not line:
                break
            m = re.search(rb"DevTools listening on (ws://\S+)", line)
            if m:
                ws_url = m.group(1).decode()
                break
        if not ws_url:
            return ToolResult(f"The browser ({browser}) didn't start.", error=True)
        async with websockets.connect(ws_url, max_size=64 * 2**20) as ws:
            cdp = CDP(ws)
            tid = (await cdp.send("Target.createTarget", {"url": "about:blank"}, session=False))["targetId"]
            cdp.session = (await cdp.send("Target.attachToTarget", {"targetId": tid, "flatten": True}, session=False))["sessionId"]
            reqs: dict = {}

            def on(m):
                p = m.get("params", {})
                k = m["method"]
                if k == "Runtime.consoleAPICalled" and p.get("type") in ("error", "warning", "assert", "log", "info"):
                    console.append((p["type"], " ".join(_arg_text(a) for a in p.get("args", []))[:400]))
                elif k == "Runtime.exceptionThrown":
                    d = p.get("exceptionDetails", {})
                    exceptions.append(((d.get("exception") or {}).get("description") or d.get("text") or "error")[:600])
                elif k == "Log.entryAdded" and p.get("entry", {}).get("level") in ("error", "warning"):
                    e = p["entry"]
                    console.append((e["level"], f"{e.get('text', '')} {e.get('url', '')}".strip()[:400]))
                elif k == "Network.requestWillBeSent":
                    reqs[p["requestId"]] = p["request"]["url"]
                elif k == "Network.responseReceived" and p["response"].get("status", 0) >= 400:
                    failed.append(f"{p['response']['status']} {p['response']['url'][:200]}")
                elif k == "Network.loadingFailed" and not p.get("canceled"):
                    failed.append(f"{p.get('errorText')} {reqs.get(p['requestId'], '')[:200]}")
            cdp.listeners.append(on)
            for m in ("Page.enable", "Runtime.enable", "Log.enable", "Network.enable"):
                await cdp.send(m)
            await cdp.send("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 1, "mobile": w < 700})
            await cdp.send("Page.navigate", {"url": url})
            if not await cdp.wait_for("Page.loadEventFired", 20):
                notes.append("The page didn't finish loading within 20 s.")
            await asyncio.sleep(float(args.get("wait") or 1))

            async def js(expr: str):
                r = await cdp.send("Runtime.evaluate", {"expression": expr, "awaitPromise": True, "returnByValue": True}, timeout=30)
                if r.get("exceptionDetails"):
                    raise RuntimeError((r["exceptionDetails"].get("exception") or {}).get("description") or r["exceptionDetails"].get("text"))
                return (r.get("result") or {}).get("value")

            for i, act in enumerate(args.get("actions") or []):
                try:
                    if "click" in act:
                        ok = await js(f"(() => {{ const e = document.querySelector({json.dumps(act['click'])}); if (!e) return false; e.scrollIntoView({{block:'center'}}); e.click(); return true; }})()")
                        notes.append(f"click {act['click']}: {'done' if ok else 'no such element'}")
                    elif "type" in act:
                        t = act["type"]  # ["#sel", "text"], or {"type": "#sel", "text": "..."}, or {"selector": "#sel", "type": "..."}
                        sel, val = (t + ["", ""])[:2] if isinstance(t, list) else (t, "") if "text" in act else (act.get("selector", ""), t)
                        if "text" in act:
                            val = str(act["text"])
                        ok = await js(f"(() => {{ const e = document.querySelector({json.dumps(sel)}); if (!e) return false; e.focus(); e.value = {json.dumps(val)}; "
                                      "e.dispatchEvent(new Event('input', {bubbles:true})); e.dispatchEvent(new Event('change', {bubbles:true})); return true; })()")
                        notes.append(f"type into {sel}: {'done' if ok else 'no such element'}")
                    elif "press" in act:
                        key = str(act["press"])
                        for t in ("keyDown", "keyUp"):
                            await cdp.send("Input.dispatchKeyEvent", {"type": t, "key": key, "code": key if len(key) > 1 else f"Key{key.upper()}",
                                                                      "text": key if len(key) == 1 and t == "keyDown" else ""})
                        notes.append(f"press {key}")
                    elif "wait" in act:
                        await asyncio.sleep(min(15, float(act["wait"])))
                    elif "eval" in act:
                        notes.append(f"eval {i + 1}: {json.dumps(await js(act['eval']))[:600]}")
                except Exception as e:  # noqa: BLE001
                    notes.append(f"action {i + 1} failed: {e}")
                await asyncio.sleep(0.25)
            if args.get("eval"):
                try:
                    eval_out = json.dumps(await js(args["eval"]))[:2000]
                except Exception as e:  # noqa: BLE001
                    eval_out = f"error: {e}"
            title = await js("document.title") or ""
            text = (await js("document.body ? document.body.innerText : ''") or "")[:1500]
            shot = await cdp.send("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": bool(args.get("full_page"))}, timeout=30)
            ctx.sandbox.mkdir(parents=True, exist_ok=True)
            name = f"page_{uuid.uuid4().hex[:6]}.png"
            (ctx.sandbox / name).write_bytes(base64.b64decode(shot["data"]))
            shot_rel = name
            cdp.reader.cancel()
    except Exception as e:  # noqa: BLE001
        notes.append(f"Browser error: {e}")
    finally:
        with contextlib.suppress(Exception):
            system.kill_tree(proc.pid)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), 5)
        if server:
            with contextlib.suppress(Exception):
                server.kill()
                await asyncio.wait_for(server.wait(), 5)
        shutil.rmtree(profile, ignore_errors=True)

    errors = [c for c in console if c[0] in ("error", "assert")]
    warns = [c for c in console if c[0] == "warning"]
    logs = [c for c in console if c[0] in ("log", "info")]
    lines = [f"Opened {url}" + (f" ({title})" if title else "") + f" in {time.time() - t0:.1f}s at {w}×{h}."]
    lines.append(f"Uncaught exceptions: {len(exceptions)}" + "".join(f"\n  - {x}" for x in exceptions[:8]))
    lines.append(f"Console errors: {len(errors)}" + "".join(f"\n  - {x[1]}" for x in errors[:10]))
    if warns:
        lines.append(f"Console warnings: {len(warns)}" + "".join(f"\n  - {x[1]}" for x in warns[:5]))
    lines.append(f"Failed requests: {len(failed)}" + "".join(f"\n  - {x}" for x in failed[:10]))
    if logs:
        lines.append("Console log:" + "".join(f"\n  {x[1]}" for x in logs[-10:]))
    if notes:
        lines.append("Actions and notes:" + "".join(f"\n  - {n}" for n in notes))
    if eval_out is not None:
        lines.append(f"eval result: {eval_out}")
    lines.append("Visible text:\n" + (text.strip() or "(none)"))
    media, look = [], []
    if shot_rel:
        lines.append("A screenshot is shown to the user (and to you, if you can see images).")
        media.append({"kind": "image", "url": f"/api/sandbox/{ctx.chat['id']}/{shot_rel}", "name": shot_rel, "file": shot_rel})
        look.append(str(ctx.sandbox / shot_rel))
    bad = bool(exceptions or errors or failed) or not shot_rel
    return ToolResult("\n".join(lines), media=media, error=False, look=look,
                      display={"kind": "page", "url": url, "errors": len(errors) + len(exceptions), "failed": len(failed), "ok": not bad})


# ------------------------------------------------------------------ finish_goal

async def finish_goal(args: dict, ctx: Ctx) -> ToolResult:
    goal = ctx.chat.get("goal")
    if not goal:
        return ToolResult("There's no goal set for this chat.", error=True)
    blocked = bool(args.get("blocked"))
    goal.update({"status": "blocked" if blocked else "done", "summary": (args.get("summary") or "").strip()[:2000],
                 "evidence": (args.get("evidence") or "").strip()[:2000], "finished": time.time()})
    ctx.emit({"type": "goal", "goal": goal})
    return ToolResult("Goal marked as " + ("blocked. Tell the user exactly what you need from them." if blocked
                                           else "met. Give the user a short summary of what you did and how you checked it."),
                      display={"kind": "goal", "status": goal["status"]})


RUN_TESTS = Tool(
    "run_tests",
    "Run the project's automated tests (finds pytest, npm test, cargo test, go test or make test by itself) and report pass/fail. "
    "Run it after every change; if there are no tests yet, write some first.",
    obj({"path": {"type": "string", "description": "Subfolder to test (default: the project root)."},
         "command": {"type": "string", "description": "Your own test command, if the detected one isn't right."},
         "timeout": {"type": "integer", "description": "Seconds (default 600)."}}),
    run_tests, "Running tests", "check",
)

CHECK_PAGE = Tool(
    "check_page",
    "Open a web page in a real headless browser to test it: a project HTML file (served over http) or a localhost URL of a server you "
    "started. Reports uncaught exceptions, console errors, failed requests and the visible text, and takes a screenshot. Can click, "
    "type and press keys first to test interactions. Use it to verify any web UI, game or page you build.",
    obj({"path": {"type": "string", "description": "HTML file in the project, e.g. 'index.html'."},
         "url": {"type": "string", "description": "Or a URL such as http://localhost:5173/."},
         "actions": {"type": "array", "description": "Steps run in order after loading: {\"click\": \"css selector\"}, "
                     "{\"type\": \"css selector\", \"text\": \"what to type\"}, {\"press\": \"Enter\"}, {\"wait\": 1.5}, {\"eval\": \"js expression\"}.",
                     "items": {"type": "object"}},
         "eval": {"type": "string", "description": "A JavaScript expression to evaluate at the end; its JSON value is returned."},
         "wait": {"type": "number", "description": "Seconds to wait after loading (default 1)."},
         "width": {"type": "integer"}, "height": {"type": "integer"},
         "full_page": {"type": "boolean", "description": "Screenshot the whole page, not just the window."}}),
    check_page, "Checking the page", "eye",
)

FINISH_GOAL = Tool(
    "finish_goal",
    "Mark the chat's /goal as met, once you've done all of it and verified it (tests pass, the page works). If you can't go on without "
    "the user, call it with blocked=true and say what you need.",
    obj({"summary": {"type": "string", "description": "What you did."},
         "evidence": {"type": "string", "description": "How you checked it: test results, what check_page showed."},
         "blocked": {"type": "boolean"}}, ["summary"]),
    finish_goal, "Finishing the goal", "check",
)
