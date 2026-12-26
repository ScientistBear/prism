"""The practice screen: a pretend computer (practice.html) in a headless browser, driven like a real one.

Nothing you do here touches your real desktop, so it's the safe way to see how a model copes, and it's
what the tests use.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import tempfile
import time
from pathlib import Path

from .. import config, system
from . import PAINT, Screen, ScreenError, bar_url, draw_pointer

PAGE = Path(__file__).with_name("practice.html")
APPS = {"notes": "notes", "notepad": "notes", "text editor": "notes", "files": "files", "file manager": "files",
        "explorer": "files", "calculator": "calc", "calc": "calc", "paint": "paint", **dict.fromkeys(PAINT, "paint"), "mail": "mail", "email": "mail", "e-mail": "mail"}

CDP_KEYS = {  # name -> (key, code, windowsVirtualKeyCode, text)
    "enter": ("Enter", "Enter", 13, "\r"), "tab": ("Tab", "Tab", 9, ""), "esc": ("Escape", "Escape", 27, ""),
    "backspace": ("Backspace", "Backspace", 8, ""), "delete": ("Delete", "Delete", 46, ""), "space": (" ", "Space", 32, " "),
    "up": ("ArrowUp", "ArrowUp", 38, ""), "down": ("ArrowDown", "ArrowDown", 40, ""), "left": ("ArrowLeft", "ArrowLeft", 37, ""),
    "right": ("ArrowRight", "ArrowRight", 39, ""), "home": ("Home", "Home", 36, ""), "end": ("End", "End", 35, ""),
    "pageup": ("PageUp", "PageUp", 33, ""), "pagedown": ("PageDown", "PageDown", 34, ""), "insert": ("Insert", "Insert", 45, ""),
    "ctrl": ("Control", "ControlLeft", 17, ""), "alt": ("Alt", "AltLeft", 18, ""), "shift": ("Shift", "ShiftLeft", 16, ""),
    "super": ("Meta", "MetaLeft", 91, ""), "menu": ("ContextMenu", "ContextMenu", 93, ""),
    **{f"f{i}": (f"F{i}", f"F{i}", 111 + i, "") for i in range(1, 13)},
}
MOD_BITS = {"alt": 1, "ctrl": 2, "super": 4, "shift": 8}


class PracticeScreen(Screen):
    kind = "practice"
    label = "Practice screen"
    takeover_hint = "This is a pretend computer: nothing here touches your real desktop."

    def __init__(self, width: int = 1280, height: int = 720):
        super().__init__()
        self.size = (width, height)
        self.proc = None
        self.ws = None
        self.cdp = None
        self.mods = 0
        self.last_press = (0.0, 0, 0, 0)  # time, x, y, count
        self.lock = asyncio.Lock()

    async def connect(self) -> dict:
        async with self.lock:
            if self.cdp:
                return await self.status()
            import websockets
            from ..tools.testing import CDP, find_browser
            browser = find_browser()
            if not browser:
                raise ScreenError("The practice screen needs a Chromium-based browser (Chrome, Edge, Brave or Chromium).")
            w, h = self.size
            ws_url, said = await self._launch(browser)
            if not ws_url:  # now and then Chrome quits as it starts, and starts fine the next time
                await self.disconnect()
                ws_url, said = await self._launch(browser)
            if not ws_url:
                await self.disconnect()
                raise ScreenError("The practice screen's browser didn't start." + (f" It said: {said}" if said else ""))
            self.ws = await websockets.connect(ws_url, max_size=64 * 2**20)
            cdp = CDP(self.ws)
            tid = (await cdp.send("Target.createTarget", {"url": "about:blank"}, session=False))["targetId"]
            cdp.session = (await cdp.send("Target.attachToTarget", {"targetId": tid, "flatten": True}, session=False))["sessionId"]
            await cdp.send("Page.enable")
            await cdp.send("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 1, "mobile": False})
            await cdp.send("Page.navigate", {"url": PAGE.as_uri()})
            await cdp.wait_for("Page.loadEventFired", 15)
            self.cdp = cdp
            await self._paint()
            await self.show_bar()
            self.pointer = (w / 2, h / 2)
            self.touch()
            return await self.status()

    async def _launch(self, browser: str) -> tuple[str | None, str]:
        """Start the browser; returns the address to drive it by (None if it didn't start) and the last thing it said."""
        w, h = self.size
        profile = tempfile.mkdtemp(prefix="prism-practice-")
        self.proc = await asyncio.create_subprocess_exec(
            browser, "--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", "--mute-audio", "--no-first-run",
            "--remote-debugging-port=0", f"--user-data-dir={profile}", f"--window-size={w},{h}", "about:blank",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE, **system.detached())
        said, end = "", time.time() + 20
        while (left := end - time.time()) > 0:
            try:
                line = await asyncio.wait_for(self.proc.stderr.readline(), left)
            except asyncio.TimeoutError:
                break
            if not line:
                break
            m = re.search(rb"DevTools listening on (ws://\S+)", line)
            if m:
                return m.group(1).decode(), said
            said = line.decode(errors="replace").strip()[:200] or said
        return None, said

    async def _paint(self):
        """The Paint window holds Prism's own paint page."""
        page = (config.WEB / "paint.html").read_text(encoding="utf-8")
        await self.eval(f"document.getElementById('paintpage').srcdoc = {json.dumps(page)}")

    async def show_bar(self):
        """Put the Computer bar (its status, notes and drawings) over the pretend desktop, as on a real one.
        It only shows things: clicks go through it to the page."""
        url = bar_url("practice")
        if url and self.cdp:
            await self.eval("""(() => { if (document.getElementById('prism-bar')) return;
                const f = document.createElement('iframe'); f.id = 'prism-bar'; f.src = %s; f.setAttribute('allowtransparency', 'true');
                f.style.cssText = 'position:fixed;inset:0;width:100%%;height:100%%;border:0;pointer-events:none;z-index:2147483647;background:transparent;color-scheme:normal';
                document.documentElement.appendChild(f); })()""" % json.dumps(url))

    async def disconnect(self):
        try:
            if self.ws:
                await self.ws.close()
        except Exception:  # noqa: BLE001
            pass
        if self.proc and self.proc.returncode is None:
            system.kill_tree(self.proc.pid)
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except (asyncio.TimeoutError, ProcessLookupError):
                pass
        self.proc = self.ws = self.cdp = None

    async def status(self) -> dict:
        return {"state": "live" if self.cdp else "idle", "size": list(self.size), "error": "", "windows": True, "how": "practice",
                "bar": bool(self.cdp and bar_url("practice"))}

    def _need(self):
        if not self.cdp:
            raise ScreenError("The practice screen isn't open.")
        return self.cdp

    async def eval(self, expr: str):
        r = await self._need().send("Runtime.evaluate", {"expression": expr, "returnByValue": True})
        return (r.get("result") or {}).get("value")

    async def page_state(self) -> dict:
        return await self.eval("window.__state") or {}

    async def reset(self):
        await self._need().send("Page.reload", {})
        await asyncio.sleep(0.6)
        await self._paint()
        await self.show_bar()

    async def frame(self, fresh: float = 0.0) -> bytes:
        try:
            r = await self._need().send("Page.captureScreenshot", {"format": "jpeg", "quality": 88}, timeout=10)
        except (asyncio.TimeoutError, ConnectionError):
            raise ScreenError("The practice screen stopped answering.") from None
        self.touch()
        return await asyncio.to_thread(draw_pointer, base64.b64decode(r["data"]), self.pointer)

    async def state(self) -> dict:
        wins = await self.eval("""[...document.querySelectorAll('.win.open')].sort((a, b) => b.style.zIndex - a.style.zIndex)
            .map((w, i) => { const r = w.getBoundingClientRect(); return {id: w.id, title: w.querySelector('.bar').firstChild.textContent.trim(),
            app: w.id, x: r.left, y: r.top, w: r.width, h: r.height, active: i === 0, minimized: false}; })""") if self.cdp else []
        return {"cursor": list(self.pointer) if self.pointer else None, "user_moved_ago": None, "stop_ago": None, "windows": wins or []}

    async def _move(self, x, y):
        await self._need().send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "modifiers": self.mods})

    async def _button(self, button, down):
        x, y = self.pointer or (0, 0)
        count = 1
        if down:
            t, lx, ly, lc = self.last_press
            count = lc + 1 if time.time() - t < 0.5 and abs(x - lx) < 5 and abs(y - ly) < 5 else 1
            self.last_press = (time.time(), x, y, count)
        else:
            count = self.last_press[3] or 1
        await self._need().send("Input.dispatchMouseEvent", {"type": "mousePressed" if down else "mouseReleased", "x": x, "y": y,
                                                              "button": button, "clickCount": count, "modifiers": self.mods})

    async def _scroll(self, dx, dy):
        x, y = self.pointer or (0, 0)
        await self._need().send("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y, "deltaX": dx * 100, "deltaY": dy * 100})

    async def _key(self, key, down):
        if key in MOD_BITS:
            self.mods = self.mods | MOD_BITS[key] if down else self.mods & ~MOD_BITS[key]
        if key in CDP_KEYS:
            k, code, vk, text = CDP_KEYS[key]
        elif len(key) == 1:
            k, code, vk = key, (f"Key{key.upper()}" if key.isalpha() else (f"Digit{key}" if key.isdigit() else "")), ord(key.upper())
            text = key if not (self.mods & (1 | 2 | 4)) else ""
        else:
            raise ScreenError(f"unknown key '{key}'")
        ev = {"type": ("keyDown" if text else "rawKeyDown") if down else "keyUp", "key": k, "code": code,
              "windowsVirtualKeyCode": vk, "modifiers": self.mods}
        if down and text:
            ev["text"] = text
        await self._need().send("Input.dispatchKeyEvent", ev)

    async def _text(self, text):
        for i, part in enumerate(text.replace("\r", "").split("\n")):
            if i:
                await self.press(["enter"])
            if part:
                await self._need().send("Input.insertText", {"text": part})

    async def focus(self, wid: str) -> bool:
        return bool(await self.eval(f"(() => {{ const w = document.getElementById({wid!r}); if (!w) return false; "
                                    "w.classList.add('open'); w.style.zIndex = 1000 + Date.now() % 100000; return true; })()"))

    async def open(self, target: str) -> str:
        app = APPS.get(target.strip().lower())
        if not app:
            raise ScreenError(f"The practice screen only has Notes, Files, Calculator, Mail and Paint (not '{target}').")
        await self.eval(f"open({app!r})")
        return f"started {target}"
