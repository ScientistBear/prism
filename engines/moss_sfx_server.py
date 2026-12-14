"""MOSS-SoundEffect v2 server for Prism. Run it with the model's own Python:

    moss-tts/moss_soundeffect_v2/.venv/bin/python moss_sfx_server.py <weights dir> --host 127.0.0.1 --port 7863

<weights dir> is the downloaded OpenMOSS-Team/MOSS-SoundEffect-v2.0 folder (DiT + DAC VAE + Qwen3 text encoder).

    GET  /health      {"status": "ok", "loaded": bool, "busy": bool, "progress": 0..1, "sample_rate": 48000, "max_seconds": 30}
    POST /v1/sfx      form: prompt, seconds, steps, cfg, seed, negative_prompt
                      -> FLAC (48 kHz mono); X-Seconds and X-Took headers

The model loads on the first request. The pipeline always denoises a full 30 s latent and crops it, so a
take costs about the same whatever its length. With `--compile` (or PRISM_MOSS_COMPILE=1) the denoiser
runs under torch.compile with CUDA graphs: faster, but the first call compiles for a few minutes and needs
a C compiler; without it TORCHDYNAMO is switched off.
"""

from __future__ import annotations

import argparse
import io
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger("moss-sfx")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

state: dict = {"weights": None, "pipe": None, "progress": 0.0, "loading": False}
busy = threading.Lock()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("weights")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=7863)
    ap.add_argument("--compile", action="store_true", default=os.environ.get("PRISM_MOSS_COMPILE") == "1")
    ap.add_argument("--full-precision", action="store_true", help="keep the DiT in float32 (needs more than 16 GB)")
    ap.add_argument("--no-offload", action="store_true", help="keep every part on the card all the time")
    a = ap.parse_args()
    if not a.compile:
        os.environ["TORCHDYNAMO_DISABLE"] = "1"  # before torch is imported

    import numpy as np
    import soundfile as sf
    import torch
    import uvicorn
    from fastapi import FastAPI, Form, HTTPException
    from fastapi.responses import JSONResponse, Response

    from moss_soundeffect_v2 import MossSoundEffectPipeline

    w = Path(a.weights).resolve()
    if not (w / "model_index.json").exists():
        raise SystemExit(f"No MOSS-SoundEffect weights in {w}")
    state["weights"] = w
    app = FastAPI(title="MOSS-SoundEffect v2 for Prism")

    def pipe():
        if state["pipe"] is None:
            state["loading"] = True
            t0 = time.time()
            p = MossSoundEffectPipeline.from_pretrained(str(w), torch_dtype=torch.bfloat16, device="cuda")
            eng = p.engine
            # As shipped, the DiT stays in float32 (5.3 GB) next to the text encoder and VAE, and a take runs out of
            # memory on a 16 GB card. It already runs under bf16 autocast, so keep its weights in bf16 too, and let
            # the pipeline move each part onto the card only while it's working (text encoder, DiT, then VAE).
            if not a.full_precision:  # weights only: a plain .to(bf16) also flattens its complex RoPE tables
                for prm in eng.dit.parameters():
                    if prm.is_floating_point():
                        prm.data = prm.data.to(torch.bfloat16)
            if not a.no_offload:
                eng.vram_management_enabled = True
                eng.load_models_to_device([])
            torch.cuda.empty_cache()
            state["pipe"] = p
            state["loading"] = False
            log.info("loaded in %.1f s (DiT %s, offload %s), %.1f GB on the card", time.time() - t0,
                     "fp32" if a.full_precision else "bf16", "off" if a.no_offload else "on", torch.cuda.memory_allocated() / 1e9)
        return state["pipe"]

    def tracker(iterable, *args, **kwargs):
        """Stands in for tqdm: records how far the denoising has got, for /health."""
        items = list(iterable)
        for i, x in enumerate(items):
            state["progress"] = i / max(len(items), 1)
            yield x
        state["progress"] = 1.0

    @app.get("/health")
    def health() -> JSONResponse:
        p = state["pipe"]
        return JSONResponse({"status": "ok", "loaded": p is not None, "loading": state["loading"], "busy": busy.locked(),
                             "progress": round(state["progress"], 3), "sample_rate": p.sample_rate if p else 48000,
                             "max_seconds": p.max_inference_seconds if p else 30})

    @app.post("/v1/sfx")
    def sfx(prompt: str = Form(...), seconds: float = Form(10.0), steps: int = Form(100), cfg: float = Form(4.0),
            seed: int = Form(0), negative_prompt: str = Form("")) -> Response:
        prompt = prompt.strip()
        if not prompt:
            raise HTTPException(400, "Describe the sound.")
        if not busy.acquire(blocking=False):
            raise HTTPException(409, "A sound is already being made.")
        try:
            state["progress"] = 0.0
            p = pipe()
            seconds = max(0.5, min(float(seconds), float(p.max_inference_seconds)))
            t0 = time.time()
            audio = p(prompt=prompt, seconds=seconds, num_inference_steps=max(1, min(int(steps), 200)),
                      cfg_scale=float(cfg), seed=int(seed), negative_prompt=negative_prompt.strip(), progress_bar_cmd=tracker)
            wav = audio.detach().float().cpu().numpy()[0].T  # (T, C)
            wav = np.clip(wav, -1.0, 1.0)
            buf = io.BytesIO()
            sf.write(buf, wav, p.sample_rate, format="FLAC")
            took = time.time() - t0
            log.info("%.1f s of sound in %.1f s, peak %.1f GB: %s", seconds, took, torch.cuda.max_memory_allocated() / 1e9, prompt[:80])
            torch.cuda.reset_peak_memory_stats()
            return Response(buf.getvalue(), media_type="audio/flac",
                            headers={"X-Seconds": f"{seconds:.1f}", "X-Took": f"{took:.1f}", "X-Sample-Rate": str(p.sample_rate)})
        except HTTPException:
            raise
        except torch.cuda.OutOfMemoryError:
            log.exception("out of graphics memory")
            state["pipe"] = None
            torch.cuda.empty_cache()
            raise HTTPException(507, "The graphics card ran out of memory; try again with nothing else running.") from None
        finally:
            state["progress"] = 0.0
            busy.release()

    log.info("weights: %s (compile %s)", w, "on" if a.compile else "off")
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
