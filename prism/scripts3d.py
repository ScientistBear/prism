"""Run one of the engines/ scripts that make 3D models in their own Python environment (Hi3D, Hunyuan3D 2.0).

One process per job, on the host where the GPU driver is. A script reports on stdout with lines
"PROGRESS <0..1> <text>" and "INFO <name> <number> ...", and writes one file.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
from pathlib import Path

from . import config, procs, system

log = logging.getLogger("prism.scripts3d")
ENV = {"PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True", "HF_HUB_OFFLINE": "1"}


class ScriptError(Exception):
    pass


def vram_gb() -> float:
    try:
        out = subprocess.run(procs.host_cmd(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"]),
                             capture_output=True, text=True, timeout=10).stdout
        return float(out.split()[0]) / 1024
    except Exception:
        return 16.0


async def run(name: str, python: Path, script: Path, args: list[str], out: Path, on_progress=None,
              memory_tip: str = "Try a lower detail.") -> dict:
    """Run the script to the end; returns the numbers it reported. `name` is what errors call it."""
    argv = [str(python), str(script), *args]
    log.info("%s: %s", name, " ".join(argv))
    log_name = script.stem.split("_")[0] + ".log"
    log_path = config.DATA / "logs" / log_name
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if procs.HOST_EXEC:  # the host doesn't see this container's environment
        argv, env_kw = procs.host_cmd(["env", *[f"{k}={v}" for k, v in ENV.items()], *argv]), {}
    else:
        env_kw = {"env": {**os.environ, **ENV}}
    proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.STDOUT, **env_kw, **system.detached())
    info: dict = {}
    tail: list[str] = []
    try:
        with open(log_path, "w", encoding="utf-8") as lf:
            async for raw in proc.stdout:
                line = raw.decode(errors="replace").rstrip()
                lf.write(line + "\n")
                if line.startswith("PROGRESS "):
                    _, frac, *text = line.split(" ", 2)
                    if on_progress:
                        on_progress(float(frac), (text[0] if text else "Working"))
                elif line.startswith("INFO "):
                    info.update(dict(re.findall(r"(\w+) ([\d.]+)", line[5:])))
                elif line.strip():
                    tail = (tail + [line])[-6:]
        code = await proc.wait()
    except asyncio.CancelledError:
        _stop(proc, script)
        raise
    if code != 0 or not out.exists():
        msg = next((t for t in reversed(tail) if "Error" in t), tail[-1] if tail else f"exit {code}")
        if "OutOfMemory" in msg or "out of memory" in msg:
            msg = f"it ran out of graphics memory. {memory_tip}"
        raise ScriptError(f"{name} failed: {msg.removeprefix('Error: ')[:300]} (see data/logs/{log_name})")
    return info


def _stop(proc, script: Path):
    """Stop a run: the host-side Python is what holds the card, so stop it by its arguments too."""
    try:
        system.kill_tree(proc.pid, force=system.WINDOWS)
    except Exception:
        pass
    if system.WINDOWS:
        return
    pattern = re.escape(script.name[:-1]) + f"[{script.name[-1]}]"  # doesn't match the pkill that carries it
    try:
        subprocess.run(procs.host_cmd(["pkill", "-f", rf"^[^ ]*python[0-9.]* [^ ]*{pattern} "]), timeout=10)
    except Exception:
        pass
