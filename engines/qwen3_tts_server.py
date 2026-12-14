"""Qwen3-TTS speech server for Prism. Run it with the qwen3-tts folder's own Python:

    .venv/bin/python qwen3_tts_server.py <weights dir> --host 127.0.0.1 --port 7862

<weights dir> holds the downloaded models (Qwen3-TTS-12Hz-1.7B-CustomVoice, -VoiceDesign, -Base).
It speaks the same small API as Breeze TTS's server, so Prism talks to both the same way:

    GET  /health               {"status": "ok", "sample_rate": 24000, ...}
    POST /v1/audio/speech      form: text, instruction, speaker, language, ref_audio (file), ref_text, seed
                               -> raw 16-bit mono PCM, sample rate in the X-Sample-Rate header

Which model speaks:
    ref_audio (+ ref_text)  Base: clones the voice in the clip (it takes no instruction). With the
                            clip's words it copies the voice closely; without them it uses only
                            the voice's sound (x-vector mode), a looser copy
    speaker                 CustomVoice: one of its 9 built-in voices; instruction directs the delivery
    instruction only        VoiceDesign: the instruction describes the voice (and how it speaks)

Models load the first time they're needed; at most --keep of them (default 2, about 4.5 GB each)
stay on the graphics card, the least recently used one gives way.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import io
import logging
import random
import threading
import time
from collections import OrderedDict
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response

from qwen_tts import Qwen3TTSModel

log = logging.getLogger("qwen3-tts")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

KINDS = {"custom": "CustomVoice", "design": "VoiceDesign", "clone": "Base"}
DEFAULT_SPEAKER = "Ryan"
SAMPLE_RATE = 24000

app = FastAPI(title="Qwen3-TTS for Prism")
state: dict = {"weights": None, "keep": 2, "models": OrderedDict(), "prompts": OrderedDict()}
busy = threading.Lock()


def model_dirs(weights: Path) -> dict[str, Path]:
    """The installed model for each kind, preferring the larger 1.7B ones."""
    found = {}
    for kind, suffix in KINDS.items():
        cands = sorted(weights.glob(f"Qwen3-TTS-12Hz-*-{suffix}"), key=lambda p: ("1.7B" not in p.name, p.name))
        cands = [p for p in cands if (p / "config.json").exists() and (p / "model.safetensors").exists()
                 and (p / "speech_tokenizer" / "model.safetensors").exists()]
        if cands:
            found[kind] = cands[0]
    return found


def load(kind: str) -> Qwen3TTSModel:
    models: OrderedDict = state["models"]
    if kind in models:
        models.move_to_end(kind)
        return models[kind]
    path = model_dirs(state["weights"]).get(kind)
    if not path:
        raise HTTPException(409, f"The Qwen3-TTS {KINDS[kind]} model isn't downloaded.")
    while len(models) >= state["keep"]:
        old, m = models.popitem(last=False)
        log.info("unloading %s", old)
        del m
        gc.collect()
        torch.cuda.empty_cache()
    t0 = time.time()
    m = Qwen3TTSModel.from_pretrained(str(path), device_map="cuda:0", dtype=torch.bfloat16, attn_implementation="sdpa")
    models[kind] = m
    log.info("loaded %s (%s) in %.1f s", kind, path.name, time.time() - t0)
    return m


def seed_all(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)


def read_audio(data: bytes) -> tuple[np.ndarray, int]:
    wav, sr = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
    return wav.mean(axis=1), int(sr)


def clone_prompt(model: Qwen3TTSModel, data: bytes, ref_text: str):
    """Reading a reference clip takes a moment; keep the last few so a long text in one voice reads it once."""
    key = hashlib.sha1(data + ref_text.encode()).hexdigest()
    cache: OrderedDict = state["prompts"]
    if key in cache:
        cache.move_to_end(key)
        return cache[key]
    prompt = model.create_voice_clone_prompt(ref_audio=read_audio(data), ref_text=ref_text or None,
                                             x_vector_only_mode=not ref_text)
    cache[key] = prompt
    while len(cache) > 8:
        cache.popitem(last=False)
    return prompt


def pcm16(wav: np.ndarray) -> bytes:
    return (np.clip(np.asarray(wav, dtype=np.float32), -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


@app.get("/health")
def health() -> JSONResponse:
    return JSONResponse({"status": "ok", "sample_rate": SAMPLE_RATE, "busy": busy.locked(),
                         "loaded": list(state["models"]), "installed": sorted(model_dirs(state["weights"]))})


@app.post("/v1/audio/speech")
def speech(text: str = Form(...), instruction: str = Form(""), speaker: str = Form(""), language: str = Form("Auto"),
           ref_text: str = Form(""), seed: int = Form(42), ref_audio: UploadFile | None = File(None)) -> Response:
    text = text.strip()
    if not text:
        raise HTTPException(400, "There's nothing to say.")
    if not busy.acquire(blocking=False):
        raise HTTPException(409, "An inference request is already running.")
    try:
        language = language or "Auto"
        t0 = time.time()
        if ref_audio is not None:
            data = ref_audio.file.read()
            model = load("clone")
            prompt = clone_prompt(model, data, ref_text.strip())
            seed_all(seed)
            wavs, sr = model.generate_voice_clone(text=text, language=language, voice_clone_prompt=prompt)
            how = "clone"
        elif speaker or not instruction.strip():
            model = load("custom")
            seed_all(seed)
            wavs, sr = model.generate_custom_voice(text=text, language=language, speaker=speaker or DEFAULT_SPEAKER,
                                                   instruct=instruction.strip() or None)
            how = f"speaker {speaker or DEFAULT_SPEAKER}"
        else:
            model = load("design")
            seed_all(seed)
            wavs, sr = model.generate_voice_design(text=text, language=language, instruct=instruction.strip())
            how = "design"
        audio = pcm16(wavs[0])
        log.info("%s: %d chars -> %.1f s of audio in %.1f s", how, len(text), len(audio) / 2 / sr, time.time() - t0)
        return Response(audio, media_type="audio/pcm",
                        headers={"X-Sample-Rate": str(sr), "X-Sample-Format": "s16le", "Cache-Control": "no-store"})
    except HTTPException:
        raise
    except ValueError as e:  # an unknown speaker or language
        raise HTTPException(400, str(e)) from None
    except torch.cuda.OutOfMemoryError:
        state["models"].clear()
        gc.collect()
        torch.cuda.empty_cache()
        raise HTTPException(507, "The graphics card ran out of memory; try again with nothing else running.") from None
    finally:
        busy.release()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("weights", help="folder holding the Qwen3-TTS model folders")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=7862)
    ap.add_argument("--keep", type=int, default=2, help="models kept on the graphics card at once")
    a = ap.parse_args()
    state["weights"], state["keep"] = Path(a.weights).resolve(), max(1, a.keep)
    if not model_dirs(state["weights"]):
        raise SystemExit(f"No Qwen3-TTS models in {state['weights']}")
    log.info("models: %s", {k: p.name for k, p in model_dirs(state["weights"]).items()})
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
