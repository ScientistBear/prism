"""Updates from GitHub. Prism is a git copy, so an update is a fast-forward to the published branch,
new Python packages if requirements.txt changed, then a restart while nothing is running.

The engines (Ollama, ComfyUI) keep running across the restart, and the open page carries on: it
offers a reload once the new version answers."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import config

log = logging.getLogger("prism.update")
ROOT = config.ROOT
CHECK_EVERY = 6 * 3600
RESTART = False  # run.py starts Prism again (in place) when the server stops with this set
SERVER = None  # the uvicorn server (run.py sets it)

state = {"checked": 0.0, "behind": 0, "changes": [], "error": "", "updating": "", "dirty": False, "ahead": 0}
_task: asyncio.Task | None = None


def _git(*args: str, timeout: float = 60) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, timeout=timeout, env=env,
                       **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}))
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1] if (r.stderr or r.stdout).strip() else f"git {args[0]} failed")
    return r.stdout.strip()


def _version() -> dict:
    try:
        commit, date = _git("log", "-1", "--format=%h %cs").split()
        return {"commit": commit, "date": date}
    except Exception:  # noqa: BLE001 — not a git copy, or no git
        return {"commit": "", "date": ""}


VERSION = _version()  # what this process is running (read once: a pull changes the files, not this)


def _branch() -> str:
    try:
        return _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}").split("/", 1)[1]
    except Exception:  # noqa: BLE001
        return ""


def can_update() -> str:
    """'' when updates work, else why not."""
    if not shutil.which("git"):
        return "Git isn't installed, so Prism can't update itself."
    if not (ROOT / ".git").exists():
        return "This copy of Prism wasn't downloaded with git, so it can't update itself. See the README."
    if not _branch():
        return "This copy of Prism isn't linked to GitHub, so there's nowhere to update from."
    return ""


def info() -> dict:
    return {**state, "version": VERSION, "auto": bool(config.get("auto_update")), "unavailable": can_update(),
            "busy": busy()}


def busy() -> str:
    """What's running that a restart would interrupt ('' when nothing is)."""
    from . import agent
    from .downloads import get_manager
    from .generate import generator
    if any(j.status in ("running", "queued") for j in generator.jobs.values()):
        return "a generation"
    if any(not r.done for r in agent.runs.values()):
        return "a chat"
    if any(j.status in ("running", "queued") for j in get_manager().jobs.values()):
        return "a download"
    return ""


def _check() -> dict:
    why = can_update()
    if why:
        state.update(error=why, behind=0, changes=[])
        return state
    branch = _branch()
    try:
        _git("fetch", "--quiet", "origin", branch, timeout=90)
        up = f"origin/{branch}"
        state["behind"] = int(_git("rev-list", "--count", f"HEAD..{up}"))
        state["ahead"] = int(_git("rev-list", "--count", f"{up}..HEAD"))
        state["changes"] = _git("log", "--format=%s", "-n", "30", f"HEAD..{up}").splitlines() if state["behind"] else []
        state["dirty"] = bool(_git("status", "--porcelain", "--untracked-files=no"))
        state["error"] = ""
    except Exception as e:  # noqa: BLE001
        state["error"] = f"Couldn't check for updates: {e}"
    state["checked"] = time.time()
    return state


async def check() -> dict:
    return await asyncio.to_thread(_check)


def _req_hash() -> str:
    p = ROOT / "requirements.txt"
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ""


def _install_requirements():
    uv = shutil.which("uv") or next((str(p) for p in (Path.home() / ".local/bin/uv", Path.home() / ".cargo/bin/uv",
                                                       Path.home() / ".local/bin/uv.exe", Path.home() / ".cargo/bin/uv.exe") if p.exists()), None)
    req = str(ROOT / "requirements.txt")
    cmd = [uv, "pip", "install", "--python", sys.executable, "-r", req] if uv else [sys.executable, "-m", "pip", "install", "-r", req]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if r.returncode:
        raise RuntimeError("installing the new Python packages failed: " + (r.stderr or r.stdout).strip()[-400:])


def _apply():
    if state["dirty"]:
        raise RuntimeError("This copy has changes of its own, so Prism won't overwrite them. Commit or undo them first.")
    branch = _branch()
    old, before = _git("rev-parse", "HEAD"), _req_hash()
    state["updating"] = "Downloading the update"
    _git("merge", "--ff-only", f"origin/{branch}")
    try:
        if _req_hash() != before:
            state["updating"] = "Installing new Python packages"
            _install_requirements()
    except Exception:
        _git("reset", "--keep", old)  # back to the version that worked
        raise
    state.update(behind=0, changes=[])


async def apply(force: bool = False) -> dict:
    """Update and restart. Without force it waits for nothing to be running."""
    if state["updating"]:
        return info()
    what = busy()
    if what and not force:
        raise RuntimeError(f"Prism is busy with {what}. It updates when that's done.")
    try:
        await asyncio.to_thread(_apply)
    except Exception as e:
        state["updating"] = ""
        state["error"] = str(e)
        raise
    state["updating"] = "Restarting"
    restart()
    return info()


def restart():
    """Stop the server and start Prism again in this same process (run.py does the starting)."""
    global RESTART
    RESTART = True
    loop = asyncio.get_running_loop()
    if SERVER is not None:
        loop.call_later(0.5, lambda: setattr(SERVER, "should_exit", True))
    else:
        loop.call_later(0.5, lambda: os.kill(os.getpid(), signal.SIGTERM))


async def _loop():
    await asyncio.sleep(90)  # let Prism settle first
    while True:
        try:
            if not can_update():
                await check()
                if state["behind"] and config.get("auto_update") and not state["dirty"]:
                    # wait for a quiet moment: nothing running, now or in the next few minutes' checks
                    while busy():
                        await asyncio.sleep(120)
                    log.info("updating Prism: %d new change(s)", state["behind"])
                    await apply()
                    return
        except Exception as e:  # noqa: BLE001
            log.warning("auto-update: %s", e)
        await asyncio.sleep(CHECK_EVERY)


def start():
    global _task
    if _task is None or _task.done():
        _task = asyncio.ensure_future(_loop())
