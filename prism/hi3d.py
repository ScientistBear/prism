"""Hi3D 1.0: sharpen a 3D model's shape, guided by a picture of the same object.

Hi3D (formerly Sparc3D) is a refiner, not a generator: it takes a rough model (TRELLIS.2, Hunyuan 3D,
any GLB) plus a picture and returns much finer geometry. It makes shape only, with no colours or
textures. It lives in a hi3d folder next to ComfyUI with its own Python 3.10 environment
(torch 2.5 + flash-attn + spconv) and weights in hi3d/weights/Hi3Dv1.0; engines/hi3d_refine.py runs
one refinement per process, on the host where the GPU driver is.

On a 16 GB card it keeps its weights in system memory and streams them in (peak about 6 GB at 1024);
about 5 minutes at 1024. Licence: the Hi3D Open License (commercial use allowed under 1M USD
monthly revenue / 200k monthly users; show "Powered by Hi3D 1.0").
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import signal
from pathlib import Path

from . import config, procs, system

log = logging.getLogger("prism.hi3d")

ID = "3d_hi3d_refine"
TITLE = "Hi3D 1.0: Refine a 3D model"
SCRIPT = config.ROOT / "engines" / "hi3d_refine.py"


class Hi3DError(Exception):
    pass


def folder() -> Path | None:
    d = config.get("hi3d_dir")
    if d and Path(d, "sparc3d").is_dir():
        return Path(d)
    for cand in (config.ROOT.parent / "hi3d", Path(config.get("comfy_dir") or ".").parent / "hi3d"):
        if (cand / "sparc3d").is_dir():
            return cand
    return None


def python() -> Path | None:
    d = folder()
    p = system.venv_python(d) if d else None
    return p if p and p.exists() else None


def weights() -> Path | None:
    d = folder()
    w = d / "weights" / "Hi3Dv1.0" if d else None
    return w if w and (w / "transformer_1024" / "model.safetensors").exists() else None


def installed() -> bool:
    return bool(python() and weights())


def catalog_entry() -> dict:
    return {
        "id": ID, "title": TITLE, "family": "Hi3D", "families": ["Hi3D"],
        "description": "Sharpens the shape of a 3D model you already made (TRELLIS.2, Hunyuan 3D, any GLB), guided by a picture "
                       "of the same object. Shape only: the result has no colours or textures. About 5 minutes on a 16 GB card.",
        "tags": ["3D"], "date": "2026-10-24", "size": 7_700_000_000, "vram": None, "usage": 0,
        "user": False, "recommended": True, "rank": 0, "supported": True, "problems": [], "files": [],
        "kind": "3d", "task": "refine3d", "needs_image": "optional", "image_count": 1, "engine": "hi3d",
        "params": {"seed": {"default": 0}, "resolution": {"default": 1024, "options": [512, 1024, 1536]},
                   "steps": {"default": 25}, "remove_background": {"default": True}, "model3d": {"default": None}},
    }


def _vram_gb() -> float:
    try:
        import subprocess
        out = subprocess.run(procs.host_cmd(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"]),
                             capture_output=True, text=True, timeout=10).stdout
        return float(out.split()[0]) / 1024
    except Exception:
        return 16.0


async def refine(image: Path, mesh: Path, out: Path, resolution: int = 1024, steps: int = 25, seed: int = 0,
                 remove_background: bool = True, on_progress=None) -> dict:
    """Run one refinement; writes `out` (a GLB) and returns what the run reported."""
    if not installed():
        raise Hi3DError("Hi3D isn't installed (expected a hi3d folder next to ComfyUI with .venv and weights/Hi3Dv1.0).")
    args = [str(python()), str(SCRIPT), "--model", str(weights()), "--image", str(image), "--coarse-mesh", str(mesh),
            "--output", str(out), "--resolution", str(resolution), "--steps", str(steps), "--seed", str(seed)]
    # its weights alone are about 10 GB: below 24 GB they live in system memory and stream in
    if _vram_gb() < 24 or resolution >= 1536:
        args.append("--offload")
    if remove_background:
        args.append("--remove-background")
    env = {"PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True", "HF_HUB_OFFLINE": "1"}
    log.info("Hi3D: %s", " ".join(args))
    log_path = config.DATA / "logs" / "hi3d.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if procs.HOST_EXEC:  # the host doesn't see this container's environment
        argv, env_kw = procs.host_cmd(["env", *[f"{k}={v}" for k, v in env.items()], *args]), {}
    else:
        argv, env_kw = args, {"env": {**os.environ, **env}}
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
                        on_progress(float(frac), (text[0] if text else "Refining"))
                elif line.startswith("INFO "):
                    info.update(dict(re.findall(r"(\w+) ([\d.]+)", line[5:])))
                elif line.strip():
                    tail = (tail + [line])[-6:]
        code = await proc.wait()
    except asyncio.CancelledError:
        _stop(proc)
        raise
    if code != 0 or not out.exists():
        msg = next((t for t in reversed(tail) if "Error" in t), tail[-1] if tail else f"exit {code}")
        if "OutOfMemory" in msg or "out of memory" in msg:
            msg = "Hi3D ran out of graphics memory. Try a lower resolution."
        raise Hi3DError(f"Hi3D failed: {msg[:300]} (see data/logs/hi3d.log)")
    return info


def _stop(proc):
    """Stop a refinement: the host-side Python is what holds the card, so stop it by its arguments too."""
    try:
        system.kill_tree(proc.pid, force=system.WINDOWS)
    except Exception:
        pass
    if system.WINDOWS:
        return
    try:
        import subprocess
        subprocess.run(procs.host_cmd(["pkill", "-f", r"^[^ ]*python[0-9.]* [^ ]*hi3d_refin[e]\.py "]), timeout=10)
    except Exception:
        pass
