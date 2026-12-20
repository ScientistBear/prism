"""Project files, the terminal and a Python sandbox."""

from __future__ import annotations

import asyncio
import difflib
import fnmatch
import os
import re
import sys
import time
import uuid
from pathlib import Path

from .. import config, system
from . import Ctx, Tool, ToolResult, obj

IGNORE_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", "dist", "build",
               ".next", ".cache", ".idea", ".vscode", "target", ".gradle", ".tox"}
MAX_OUT = 16000


def _resolve(ctx: Ctx, path: str) -> Path:
    root = ctx.workspace.resolve()
    p = Path(path or ".")
    p = (p if p.is_absolute() else root / p).resolve()
    if p != root and root not in p.parents:
        raise PermissionError(f"{path} is outside the project folder {root}")
    return p


def _rel(ctx: Ctx, p: Path) -> str:
    try:
        return str(p.relative_to(ctx.workspace.resolve())) or "."
    except ValueError:
        return str(p)


def _diff(old: str, new: str, name: str, limit: int = 120) -> str:
    lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(), f"a/{name}", f"b/{name}", lineterm="", n=2))
    if len(lines) > limit:
        lines = lines[:limit] + [f"… {len(lines) - limit} more diff lines"]
    return "\n".join(lines)


async def list_dir(args: dict, ctx: Ctx) -> ToolResult:
    try:
        root = _resolve(ctx, args.get("path", "."))
    except PermissionError as e:
        return ToolResult(str(e), error=True)
    if not root.exists():
        return ToolResult(f"{args.get('path')} does not exist.", error=True)
    depth = max(1, min(int(args.get("depth") or 2), 6))
    lines, count = [], 0

    def walk(d: Path, level: int, prefix: str):
        nonlocal count
        try:
            entries = sorted(d.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        except OSError:
            return
        for e in entries:
            if count >= 500:
                return
            if e.name in IGNORE_DIRS or (e.name.startswith(".") and e.name not in (".env.example", ".gitignore", ".github")):
                continue
            count += 1
            if e.is_dir():
                lines.append(f"{prefix}{e.name}/")
                if level < depth:
                    walk(e, level + 1, prefix + "  ")
            else:
                try:
                    sz = e.stat().st_size
                except OSError:
                    sz = 0
                lines.append(f"{prefix}{e.name}  ({_human(sz)})")

    walk(root, 1, "")
    if count >= 500:
        lines.append("… (listing truncated)")
    return ToolResult(f"{_rel(ctx, root)}/\n" + ("\n".join(lines) or "(empty)"), display={"kind": "tree", "path": _rel(ctx, root)})


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


async def read_file(args: dict, ctx: Ctx) -> ToolResult:
    try:
        p = _resolve(ctx, args["path"])
    except (PermissionError, KeyError) as e:
        return ToolResult(str(e), error=True)
    if not p.is_file():
        return ToolResult(f"{args['path']} is not a file.", error=True)
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return ToolResult(str(e), error=True)
    lines = text.splitlines()
    start = max(1, int(args.get("offset") or 1))
    limit = max(1, min(int(args.get("limit") or 600), 2000))
    chunk = lines[start - 1:start - 1 + limit]
    body = "\n".join(f"{i:>5}  {ln}" for i, ln in enumerate(chunk, start))
    more = len(lines) - (start - 1 + len(chunk))
    tail = f"\n… {more} more lines (use offset={start + len(chunk)})" if more > 0 else ""
    return ToolResult(f"{_rel(ctx, p)} ({len(lines)} lines)\n{body}{tail}", display={"kind": "file", "path": _rel(ctx, p), "lines": len(lines)})


async def write_file(args: dict, ctx: Ctx) -> ToolResult:
    try:
        p = _resolve(ctx, args["path"])
    except (PermissionError, KeyError) as e:
        return ToolResult(str(e), error=True)
    content = args.get("content", "")
    old = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="")  # exactly as given, on Windows too
    diff = _diff(old, content, _rel(ctx, p))
    verb = "Updated" if old else "Created"
    return ToolResult(f"{verb} {_rel(ctx, p)} ({len(content.splitlines())} lines).",
                      display={"kind": "diff", "path": _rel(ctx, p), "diff": diff, "created": not old})


async def edit_file(args: dict, ctx: Ctx) -> ToolResult:
    try:
        p = _resolve(ctx, args["path"])
    except (PermissionError, KeyError) as e:
        return ToolResult(str(e), error=True)
    if not p.is_file():
        return ToolResult(f"{args['path']} does not exist. Use write_file to create it.", error=True)
    old_s, new_s = args.get("old_string", ""), args.get("new_string", "")
    text = p.read_text(encoding="utf-8", errors="replace")
    n = text.count(old_s) if old_s else 0
    if n == 0 and old_s:
        # models often paste read_file's line-number gutter along with the code
        gutter = re.compile(r"^\s*\d+\s{2}", re.M)
        if all(gutter.match(ln) for ln in old_s.splitlines() if ln.strip()):
            old_s = gutter.sub("", old_s)
            if all(gutter.match(ln) for ln in new_s.splitlines() if ln.strip()):
                new_s = gutter.sub("", new_s)
            n = text.count(old_s)
    if n == 0:
        # be forgiving about trailing whitespace differences
        pattern = re.escape(old_s.strip()).replace(r"\ ", r"\s+").replace(r"\n", r"\s*\n\s*")
        m = list(re.finditer(pattern, text)) if old_s.strip() else []
        if len(m) == 1:
            new_text = text[:m[0].start()] + new_s.strip("\n") + text[m[0].end():]
        else:
            return ToolResult(f"old_string was not found in {args['path']}. Read the file again and copy the exact text.", error=True)
    elif n > 1 and not args.get("replace_all"):
        return ToolResult(f"old_string appears {n} times in {args['path']}. Add surrounding lines to make it unique or set replace_all.", error=True)
    else:
        new_text = text.replace(old_s, new_s) if args.get("replace_all") else text.replace(old_s, new_s, 1)
    p.write_text(new_text, encoding="utf-8", newline="")  # exactly as given, on Windows too
    diff = _diff(text, new_text, _rel(ctx, p))
    return ToolResult(f"Edited {_rel(ctx, p)}.", display={"kind": "diff", "path": _rel(ctx, p), "diff": diff})


async def search_files(args: dict, ctx: Ctx) -> ToolResult:
    try:
        root = _resolve(ctx, args.get("path", "."))
    except PermissionError as e:
        return ToolResult(str(e), error=True)
    try:
        rx = re.compile(args.get("pattern", ""), re.I if args.get("ignore_case", True) else 0)
    except re.error as e:
        return ToolResult(f"Bad regex: {e}", error=True)
    glob = args.get("glob")
    hits = []

    def scan():
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in IGNORE_DIRS and not d.startswith(".")]
            for f in files:
                if glob and not fnmatch.fnmatch(f, glob):
                    continue
                fp = Path(dirpath) / f
                try:
                    if fp.stat().st_size > 2_000_000:
                        continue
                    with open(fp, encoding="utf-8", errors="ignore") as fh:
                        for i, line in enumerate(fh, 1):
                            if rx.search(line):
                                hits.append(f"{_rel(ctx, fp)}:{i}: {line.rstrip()[:200]}")
                                if len(hits) >= 150:
                                    return
                except (OSError, UnicodeDecodeError):
                    continue

    await asyncio.to_thread(scan)
    if not hits:
        return ToolResult("No matches.")
    return ToolResult("\n".join(hits) + ("\n… (more matches not shown)" if len(hits) >= 150 else ""))


async def _exec(cmd: list[str], cwd: Path, timeout: int, ctx: Ctx, env: dict | None = None) -> tuple[int | None, str, float]:
    t0 = time.time()
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=str(cwd), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, **(env or {})}, **system.detached(),
    )
    out = bytearray()
    last_emit = 0.0

    async def reader():
        nonlocal last_emit
        while True:
            chunk = await proc.stdout.read(4096)
            if not chunk:
                break
            out.extend(chunk)
            if time.time() - last_emit > 0.3:
                last_emit = time.time()
                ctx.emit({"type": "tool_progress", "part_id": ctx.part_id, "output": out[-4000:].decode(errors="replace")})

    rt = asyncio.create_task(reader())
    ct = asyncio.create_task(ctx.cancel.wait())
    code = None
    try:
        done, _ = await asyncio.wait({rt, ct}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        if rt in done:
            code = await proc.wait()
        else:
            try:
                system.kill_tree(proc.pid)
            except Exception:
                proc.kill()
            out.extend(b"\n[stopped: " + (b"cancelled" if ctx.cancel.is_set() else f"timed out after {timeout}s".encode()) + b"]")
    finally:
        rt.cancel()
        ct.cancel()
    text = out.decode(errors="replace")
    if len(text) > MAX_OUT:
        text = text[:3000] + f"\n… ({len(text) - MAX_OUT} characters omitted) …\n" + text[-(MAX_OUT - 3000):]
    return code, text, time.time() - t0


async def run_command(args: dict, ctx: Ctx) -> ToolResult:
    command = (args.get("command") or "").strip()
    if not command:
        return ToolResult("No command given.", error=True)
    if not await ctx.approve("run_command", {"command": command}):
        return ToolResult("The user declined to run this command.", error=True, display={"kind": "command", "command": command, "declined": True})
    timeout = max(5, min(int(args.get("timeout") or 120), 1800))
    # Prism's own Python (with pip, pytest, numpy…) is on PATH after the system's, so `python`
    # and `pytest` work even on machines that only ship python3
    extra = [str(Path(sys.executable).parent), str(Path.home() / ".local" / "bin")]
    env = {"PATH": os.pathsep.join([os.environ.get("PATH", ""), *extra]), "PYTHONUNBUFFERED": "1"}
    prefix, _ = system.shell()
    code, text, dt = await _exec([*prefix, command], ctx.workspace, timeout, ctx, env=env)
    head = f"$ {command}\n(exit code {code}, {dt:.1f}s)\n"
    return ToolResult(head + (text or "(no output)"), error=code not in (0,),
                      display={"kind": "command", "command": command, "exit": code, "output": text, "seconds": round(dt, 1)})


PY_PRELUDE = """
import os, sys
os.environ.setdefault("MPLBACKEND", "Agg")
try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as _plt
    _orig_show = _plt.show
    def _show(*a, **k):
        import uuid as _u
        for _n in _plt.get_fignums():
            _plt.figure(_n).savefig(f"figure_{_u.uuid4().hex[:6]}.png", dpi=144, bbox_inches="tight")
        _plt.close("all")
    _plt.show = _show
except Exception:
    pass
"""


async def run_python(args: dict, ctx: Ctx) -> ToolResult:
    code_s = args.get("code") or ""
    if not code_s.strip():
        return ToolResult("No code given.", error=True)
    if not await ctx.approve("run_python", {"code": code_s}):
        return ToolResult("The user declined to run this code.", error=True)
    cwd = ctx.workspace if ctx.mode == "code" else ctx.sandbox
    cwd.mkdir(parents=True, exist_ok=True)
    before = {p: p.stat().st_mtime for p in cwd.iterdir() if p.is_file()}
    script = config.SANDBOX_DIR / f"_run_{uuid.uuid4().hex[:8]}.py"
    script.write_text(PY_PRELUDE + "\n" + code_s + "\n\ntry:\n    _plt.show()\nexcept Exception:\n    pass\n", encoding="utf-8")
    timeout = max(5, min(int(args.get("timeout") or 90), 900))
    try:
        code, text, dt = await _exec([sys.executable, "-u", str(script)], cwd, timeout, ctx, env={"MPLBACKEND": "Agg", "PYTHONUNBUFFERED": "1"})
    finally:
        script.unlink(missing_ok=True)
    media = []
    new_files = []
    for p in sorted(cwd.iterdir()):
        if p.is_file() and (p not in before or p.stat().st_mtime > before[p] + 1e-6):
            new_files.append(p.name)
            if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"):
                url = f"/api/sandbox/{ctx.chat['id']}/{p.name}" if ctx.mode != "code" else f"/api/fs/raw?path={_rel(ctx, p)}"
                media.append({"kind": "image", "url": url, "name": p.name, "file": p.name})
    extra = f"\nFiles written: {', '.join(new_files)}" if new_files else ""
    if media:
        extra += " (images are shown to the user)"
    return ToolResult(f"(exit code {code}, {dt:.1f}s)\n{text or '(no output — use print() to show results)'}{extra}",
                      error=code not in (0,), media=media,
                      display={"kind": "python", "code": code_s, "output": text, "exit": code, "files": new_files})


FILE_TOOLS = [
    Tool("list_dir", "List files and folders in the project (skips build/dependency folders).",
         obj({"path": {"type": "string", "description": "Folder relative to the project root (default '.')."},
              "depth": {"type": "integer", "description": "How deep to list (1-6, default 2)."}}), list_dir, "Listing files", "folder"),
    Tool("read_file", "Read a text file from the project with line numbers.",
         obj({"path": {"type": "string"}, "offset": {"type": "integer", "description": "First line to read (1-based)."},
              "limit": {"type": "integer", "description": "Number of lines (default 600)."}}, ["path"]), read_file, "Reading", "file"),
    Tool("write_file", "Create a new file or completely replace a file's contents. Prefer edit_file for changes to existing files.",
         obj({"path": {"type": "string"}, "content": {"type": "string", "description": "The full file contents."}}, ["path", "content"]),
         write_file, "Writing", "edit"),
    Tool("edit_file", "Replace an exact snippet in a file. old_string must match the file exactly (copy it from read_file without the line numbers) and be unique unless replace_all is true.",
         obj({"path": {"type": "string"}, "old_string": {"type": "string"}, "new_string": {"type": "string"},
              "replace_all": {"type": "boolean"}}, ["path", "old_string", "new_string"]), edit_file, "Editing", "edit"),
    Tool("search_files", "Search file contents in the project with a regular expression. Returns file:line: text.",
         obj({"pattern": {"type": "string"}, "path": {"type": "string"}, "glob": {"type": "string", "description": "Filename filter like '*.py'."},
              "ignore_case": {"type": "boolean"}}, ["pattern"]), search_files, "Searching code", "search"),
]

RUN_COMMAND = Tool(
    "run_command",
    f"Run a shell command ({system.shell()[1]}) in the project folder: build, test, install packages, git, start scripts. Long-running servers will time out; prefer commands that finish.",
    obj({"command": {"type": "string"}, "timeout": {"type": "integer", "description": "Seconds before it is stopped (default 120)."}}, ["command"]),
    run_command, "Running a command", "terminal",
)

RUN_PYTHON = Tool(
    "run_python",
    "Run Python 3 code and get its printed output. numpy, scipy, pandas, matplotlib, sympy and pillow are available. Use for calculations, data analysis, unit conversions and charts (call plt.show() or save PNGs; images are shown to the user).",
    obj({"code": {"type": "string", "description": "Complete Python script. Use print() for results."},
         "timeout": {"type": "integer", "description": "Seconds (default 90)."}}, ["code"]),
    run_python, "Running Python", "code",
)
