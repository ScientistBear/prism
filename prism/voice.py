"""Talking to Prism: speech to text with faster-whisper (Whisper base.en), on the processor.

It isn't part of the install: the first time you turn it on, Prism adds the Python packages to its own
environment (about 70 MB: faster-whisper, CTranslate2, PyAV, tokenizers, huggingface-hub) and downloads
the model (Systran/faster-whisper-base.en, 145 MB) into data/models/. On a recent processor it turns a few
seconds of speech into text in well under a second, so it doesn't take the graphics card from the model
that's using the computer.

onnxruntime, which faster-whisper lists for its optional voice-activity filter, is left out (28 MB): the
pages and the Computer bar find where you stop talking themselves.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import httpx

from . import config

log = logging.getLogger("prism.voice")

REPO = "Systran/faster-whisper-base.en"
FILES = {"config.json": 0, "tokenizer.json": 0, "vocabulary.txt": 0, "model.bin": 145_000_000}  # rough sizes, for progress
PACKAGES = [["faster-whisper>=1.1,<2", "--no-deps"], ["ctranslate2>=4,<5", "av>=11", "tokenizers>=0.13,<1", "huggingface-hub>=0.21", "tqdm"]]
IDLE_UNLOAD = 15 * 60

state = {"installing": False, "stage": "", "progress": 0.0, "error": ""}
_model = None
_model_lock = threading.Lock()
_last_used = 0.0


def model_dir() -> Path:
    d = config.get("voice_model_dir")
    return Path(d) if d else config.DATA / "models" / "faster-whisper-base.en"


def _have_packages() -> bool:
    import importlib.util
    return all(importlib.util.find_spec(m) for m in ("faster_whisper", "ctranslate2", "av", "tokenizers", "huggingface_hub"))


def _have_model() -> bool:
    d = model_dir()
    return all((d / f).is_file() and (d / f).stat().st_size > 0 for f in FILES)


def status() -> dict:
    ready = _have_packages() and _have_model()
    return {"ready": ready and not state["installing"], "installing": state["installing"], "stage": state["stage"],
            "progress": round(state["progress"], 3), "error": state["error"], "model": REPO.split("/")[-1],
            "loaded": _model is not None, "size_mb": 215}


# ---------------------------------------------------------------- setting it up

def _uv() -> str | None:
    return shutil.which("uv") or next((str(p) for p in (Path.home() / ".local/bin/uv", Path.home() / ".cargo/bin/uv",
                                                       Path.home() / ".local/bin/uv.exe", Path.home() / ".cargo/bin/uv.exe")
                                       if p.exists()), None)


def _pip(args: list[str]):
    uv = _uv()
    cmd = [uv, "pip", "install", "--python", sys.executable, *args] if uv else [sys.executable, "-m", "pip", "install", *args]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800,
                       **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}))
    if r.returncode:
        raise RuntimeError("installing the speech packages failed: " + (r.stderr or r.stdout).strip()[-400:])


async def _download():
    d = model_dir()
    d.mkdir(parents=True, exist_ok=True)
    total = sum(FILES.values()) or 1
    done = 0
    async with httpx.AsyncClient(timeout=httpx.Timeout(60, read=120), follow_redirects=True) as c:
        for name, size in FILES.items():
            out = d / name
            if out.is_file() and out.stat().st_size > 0:
                done += size
                continue
            part = d / (name + ".part")
            got = 0
            async with c.stream("GET", f"https://huggingface.co/{REPO}/resolve/main/{name}") as r:
                r.raise_for_status()
                with open(part, "wb") as f:
                    async for chunk in r.aiter_bytes(1 << 20):
                        f.write(chunk)
                        got += len(chunk)
                        state["progress"] = 0.3 + 0.7 * min(1, (done + min(got, size or got)) / total)
            part.replace(out)
            done += size


async def install() -> dict:
    """Add the packages and download the model (once). Progress is in status()."""
    if state["installing"] or (_have_packages() and _have_model()):
        return status()
    state.update(installing=True, error="", progress=0.0)

    async def go():
        try:
            if not _have_packages():
                state["stage"] = "Adding the speech packages…"
                for args in PACKAGES:
                    await asyncio.to_thread(_pip, args)
                    state["progress"] += 0.15
                import importlib
                importlib.invalidate_caches()
            state["progress"] = 0.3
            if not _have_model():
                state["stage"] = "Downloading the speech model…"
                await _download()
            state.update(stage="", progress=1.0)
            log.info("speech recognition is set up (%s)", model_dir())
        except Exception as e:  # noqa: BLE001
            log.warning("setting up speech recognition failed: %s", e)
            state["error"] = str(e) or type(e).__name__
        finally:
            state["installing"] = False
    asyncio.get_running_loop().create_task(go())
    return status()


# ---------------------------------------------------------------- listening

def _load():
    global _model
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel
            _model = WhisperModel(str(model_dir()), device="cpu", compute_type="int8", cpu_threads=min(8, os.cpu_count() or 4))
            log.info("speech model loaded")
        return _model


def _samples(audio: bytes):
    """16 kHz mono float samples. WAV is read here; anything else (a browser's WebM or MP4) by PyAV."""
    import numpy as np
    if audio[:4] == b"RIFF":
        with wave.open(io.BytesIO(audio)) as w:
            rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
            raw = w.readframes(w.getnframes())
        if width != 2:
            raise ValueError("the recording must be 16-bit")
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
        if ch > 1:
            x = x.reshape(-1, ch).mean(axis=1)
        if rate != 16000 and len(x):
            n = int(len(x) * 16000 / rate)
            x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
        return x
    from faster_whisper.audio import decode_audio
    return decode_audio(io.BytesIO(audio), sampling_rate=16000)


def _transcribe(audio: bytes, hint: str) -> str:
    global _last_used
    model = _load()
    x = _samples(audio)
    if len(x) < 16000 * 0.3:
        return ""
    peak = float(abs(x).max()) if len(x) else 0
    if peak < 0.01:  # silence
        return ""
    if peak < 0.3:  # quiet microphones: bring it up
        x = x * (0.5 / peak)
    segments, _ = model.transcribe(x, language="en", beam_size=1, condition_on_previous_text=False, vad_filter=False,
                                   initial_prompt=hint or None, without_timestamps=True)
    text = " ".join(s.text.strip() for s in segments if s.no_speech_prob < 0.8).strip()
    _last_used = time.time()
    # what Whisper writes for a cough or a breath
    if text.lower().strip(" .!?") in ("", "you", "thank you", "thanks for watching", "bye"):
        return ""
    return text


async def transcribe(audio: bytes, hint: str = "") -> str:
    if not (_have_packages() and _have_model()):
        raise RuntimeError("Speech recognition isn't set up yet.")
    return await asyncio.to_thread(_transcribe, audio, hint)


def unload_if_idle():
    global _model
    if _model is not None and time.time() - _last_used > IDLE_UNLOAD:
        with _model_lock:
            _model = None
        log.info("speech model unloaded (unused)")
