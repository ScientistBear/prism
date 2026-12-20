"""Adding Prism's MCP server (mcp/prism_mcp.py) to coding agents on this computer: Claude Code and Codex.

Claude Code: Prism shows the `claude mcp add` command (Claude Code keeps its own settings file).
Codex: Prism can add itself to ~/.codex/config.toml (or $CODEX_HOME), with a long tool timeout:
Codex gives up on a tool call after 60 s by default, and video or 3D jobs take minutes."""

from __future__ import annotations

import json
import os
import shlex
import sys
import tomllib
from pathlib import Path

from . import config

NAME = "prism"
SCRIPT = config.ROOT / "mcp" / "prism_mcp.py"
TOOL_TIMEOUT = 3600  # seconds: one long video can take most of an hour
STARTUP_TIMEOUT = 30


def _python() -> str:
    return sys.executable


def claude() -> dict:
    cmd = f"claude mcp add --scope user {NAME} -- {shlex.quote(_python())} {shlex.quote(str(SCRIPT))}"
    try:
        added = SCRIPT.name in (Path.home() / ".claude.json").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        added = False
    return {"command": cmd, "added": added}


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _codex_config() -> tuple[Path, str, dict]:
    p = codex_home() / "config.toml"
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    return p, text, (tomllib.loads(text) if text.strip() else {})


def _block() -> str:
    # JSON strings are valid TOML basic strings (same escapes), so paths with spaces or quotes are safe
    return (f"\n[mcp_servers.{NAME}]\n"
            f"command = {json.dumps(_python())}\n"
            f"args = [{json.dumps(str(SCRIPT))}]\n"
            f"startup_timeout_sec = {STARTUP_TIMEOUT}\n"
            f"tool_timeout_sec = {TOOL_TIMEOUT}\n")


def codex() -> dict:
    """Is Codex set up on this computer, and is Prism in it?"""
    home = codex_home()
    out = {"found": home.exists(), "config": str(home / "config.toml"), "added": False, "other": "", "snippet": _block().strip()}
    try:
        _, _, data = _codex_config()
    except (OSError, tomllib.TOMLDecodeError) as e:
        out["error"] = f"Couldn't read Codex's settings: {e}"
        return out
    entry = (data.get("mcp_servers") or {}).get(NAME)
    if entry:
        if any(SCRIPT.name in str(a) for a in [entry.get("command", ""), *(entry.get("args") or [])]):
            out["added"] = True
            out["timeout"] = entry.get("tool_timeout_sec")
        else:
            out["other"] = f"Codex already has a different MCP server named '{NAME}'."
    return out


def codex_add() -> dict:
    """Add Prism to Codex's config.toml. The rest of the file is kept exactly as it is."""
    state = codex()
    if state.get("error"):
        raise RuntimeError(state["error"])
    if state["added"]:
        return state
    if state["other"]:
        raise RuntimeError(state["other"] + " Remove it in Codex first.")
    p, text, _ = _codex_config()
    new = (text.rstrip("\n") + "\n" if text.strip() else "") + _block()
    tomllib.loads(new)  # must still be valid before anything is written
    p.parent.mkdir(parents=True, exist_ok=True)
    if text:
        (p.parent / "config.toml.before-prism").write_text(text, encoding="utf-8")  # a copy of how it was
    tmp = p.with_name(p.name + ".prism-tmp")
    tmp.write_text(new, encoding="utf-8")
    if p.exists():
        os.chmod(tmp, p.stat().st_mode & 0o777)
    os.replace(tmp, p)
    return codex()
