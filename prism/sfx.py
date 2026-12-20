"""Sound effects with MOSS-SoundEffect v2 (OpenMOSS, Apache-2.0).

A model made only for sound effects: 48 kHz, up to 30 s. It isn't a ComfyUI model, so it runs as its own
small server (engines/moss_sfx_server.py, with the moss-tts folder's Python), started on the host when a
sound is asked for, like the speech engines. It joins the catalog as one more Sound model, so the Sound
tab, Chat's generate_sound and the job cards treat it like the ComfyUI ones.

It needs about 7 GB of graphics memory: other engines are cleared first, and it stops again when chat,
image or video work needs the card, or after it sits idle.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import httpx

from . import config, procs, system

log = logging.getLogger("prism.sfx")

ID = "moss_soundeffect_v2"
TITLE = "MOSS-SoundEffect v2"
MAX_SECONDS = 30.0
SERVER = config.ROOT / "engines" / "moss_sfx_server.py"
ENGINE = procs.Engine("sound-moss")
ENGINE.started_by_us = bool(procs._marks().get(ENGINE.name))
_idle_task: asyncio.Task | None = None


class SfxError(Exception):
    pass


def folder() -> Path | None:
    d = config.get("moss_dir")
    for cand in ([Path(d)] if d else []) + [config.ROOT.parent / "moss-tts"]:
        if (cand / "moss_soundeffect_v2").is_dir():
            return cand
    return None


def python() -> Path | None:
    d = folder()
    p = system.venv_python(d / "moss_soundeffect_v2") if d else None
    return p if p and p.exists() else None


def weights() -> Path | None:
    d = folder()
    w = d / "weights" / "MOSS-SoundEffect-v2.0" if d else None
    if not w or not (w / "model_index.json").exists():
        return None
    if any(w.rglob("*.part")) or not any((w / "transformer").glob("*.safetensors")):
        return None  # still downloading
    return w


def installed() -> bool:
    return bool(python() and weights())


def port() -> int:
    return int(config.get("moss_port") or 7863)


def base() -> str:
    return f"http://127.0.0.1:{port()}"


def catalog_entry() -> dict:
    """How MOSS looks to the rest of Prism: a Sound model like the ComfyUI templates."""
    return {
        "id": ID, "title": TITLE, "family": "MOSS-SoundEffect", "families": ["MOSS-SoundEffect"],
        "description": "OpenMOSS's sound-effect model (1.3B DiT, Apache-2.0): 48 kHz effects and ambiences up to 30 s. "
                       "About 20 s per take whatever its length.",
        "tags": ["Text to Audio"], "date": "2026-05-26", "size": 11_200_000_000, "vram": None, "usage": 0,
        # ranked first: the user's pick for effects and one-shots (2026-12-06); Medium still makes the music
        "user": False, "recommended": True, "rank": -1, "supported": True, "problems": [], "files": [],
        "kind": "audio", "task": "sound", "needs_image": "none", "image_count": 0, "engine": "moss", "max_seconds": MAX_SECONDS,
        "params": {"prompt": {"default": ""}, "negative_prompt": {"default": ""}, "duration": {"default": 6},
                   "steps": {"default": 100}, "cfg": {"default": 4.0}, "seed": {"default": 0}},
    }


async def health() -> dict | None:
    if system.port_closed(base()):
        return None
    try:
        async with httpx.AsyncClient(timeout=2) as c:
            r = await c.get(base() + "/health")
            return r.json() if r.status_code == 200 else None
    except Exception:
        return None


async def ensure(wait: float = 120) -> None:
    if await health():
        return
    if not installed():
        raise SfxError(f"{TITLE} isn't installed (expected moss-tts/ next to Prism, with its .venv and weights).")
    if ENGINE.starting and not ENGINE.starting.done():
        await ENGINE.starting
        return

    async def start():
        args = procs.host_cmd([str(python()), str(SERVER), str(weights()), "--host", "127.0.0.1", "--port", str(port())])
        log.info("starting %s: %s", TITLE, " ".join(args))
        procs._spawn(ENGINE, args, cwd=str(folder()))
        for _ in range(int(wait * 2)):
            await asyncio.sleep(0.5)
            if await health():
                ENGINE.last_error = ""
                return
            if ENGINE.proc and ENGINE.proc.poll() is not None:
                ENGINE.last_error = f"{TITLE} exited while starting; see data/logs/{ENGINE.name}.log"
                raise SfxError(ENGINE.last_error)
        ENGINE.last_error = f"{TITLE} didn't come up in time; see data/logs/{ENGINE.name}.log"
        raise SfxError(ENGINE.last_error)

    ENGINE.starting = asyncio.ensure_future(start())
    await ENGINE.starting


def stop() -> bool:
    if not ENGINE.started_by_us:
        return False
    procs._kill(ENGINE, rf"^[^ ]*python[0-9.]* [^ ]*moss_sfx_server\.py .* --port {port()}")
    ENGINE.proc = None
    log.info("%s stopped", TITLE)
    return True


_busy = False


def release_for_other_work() -> None:
    """Chat, image, video and speech work call this: the sound engine gives the card back while idle."""
    if not _busy:
        stop()


def _schedule_idle_stop():
    global _idle_task
    minutes = float(config.get("tts_idle_minutes") or 10)
    if _idle_task and not _idle_task.done():
        _idle_task.cancel()

    async def later():
        await asyncio.sleep(minutes * 60)
        if not _busy:
            stop()
    _idle_task = asyncio.ensure_future(later())


async def _free_gpu():
    from . import tts
    tts.stop()  # a speech model and MOSS won't both fit with room to spare
    if not config.get("smart_vram", True):
        return
    from . import ollama
    from .comfy import comfy
    try:
        await comfy.free(force=True)
    except Exception:
        pass
    try:
        await ollama.unload_all()
    except Exception:
        pass


async def make(values: dict, on_progress=None) -> tuple[bytes, dict]:
    """One take: (FLAC bytes, info). `on_progress(fraction, stage)` follows the denoising."""
    global _busy
    _busy = True
    try:
        if on_progress:
            on_progress(0.0, "Freeing VRAM")
        await _free_gpu()
        if on_progress:
            on_progress(0.0, f"Starting {TITLE}")
        await ensure()
        if _idle_task and not _idle_task.done():
            _idle_task.cancel()
        data = {"prompt": values.get("prompt") or "", "seconds": str(min(float(values.get("seconds") or 6), MAX_SECONDS)),
                "steps": str(int(values.get("steps") or 100)), "cfg": str(float(values.get("cfg") if values.get("cfg") not in (None, "") else 4.0)),
                "seed": str(int(values.get("seed") or 0)), "negative_prompt": values.get("negative_prompt") or ""}

        async def post():
            async with httpx.AsyncClient(timeout=httpx.Timeout(900, connect=10)) as c:
                return await c.post(base() + "/v1/sfx", data=data)

        task = asyncio.ensure_future(post())
        while not task.done():  # follow the denoising while it runs
            await asyncio.sleep(0.6)
            h = await health()
            if on_progress and h:
                on_progress(h.get("progress") or 0.0, "Loading the model" if h.get("loading") else "Making the sound")
        r = task.result()
        if r.status_code != 200:
            try:
                msg = r.json().get("detail") or r.text
            except Exception:
                msg = r.text
            raise SfxError(f"{TITLE}: {str(msg)[:300]}")
        info = {"seconds": float(r.headers.get("x-seconds") or data["seconds"]), "took": float(r.headers.get("x-took") or 0)}
        return r.content, info
    finally:
        _busy = False
        _schedule_idle_stop()
