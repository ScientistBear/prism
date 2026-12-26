"""Hunyuan3D 2.0 (Tencent): a textured 3D model from one picture, in a standard and a Turbo version.

ComfyUI only has the shape half of 2.0, so this runs Tencent's own code: a hunyuan3d folder next to
ComfyUI with hy3dgen, its own Python 3.10 environment and weights/tencent/Hunyuan3D-2;
engines/hunyuan3d_make.py makes one model per process. Its texture renderer is built for the
processor, so it needs no CUDA toolkit.

Licence: the Tencent Hunyuan 3D 2.0 Community License, which doesn't cover the EU, the UK or South Korea.
"""

from __future__ import annotations

from pathlib import Path

from . import config, scripts3d, system

ID = "3d_hunyuan3d_2_0_textured"
TURBO_ID = "3d_hunyuan3d_2_0_turbo_textured"
IDS = (ID, TURBO_ID)
TITLE = "Hunyuan3D 2.0"
SCRIPT = config.ROOT / "engines" / "hunyuan3d_make.py"
DETAIL, FACES, TEXTURES = (256, 384, 512), (20_000, 40_000, 100_000), (1024, 2048, 4096)


def folder() -> Path | None:
    for cand in (config.get("hunyuan3d_dir"), config.ROOT.parent / "hunyuan3d", Path(config.get("comfy_dir") or ".").parent / "hunyuan3d"):
        if cand and Path(cand, "hy3dgen").is_dir():
            return Path(cand)
    return None


def installed(turbo: bool = False) -> bool:
    d = folder()
    py = system.venv_python(d) if d else None
    if not py or not py.exists():
        return False
    w, kind = d / "weights" / "tencent" / "Hunyuan3D-2", "-turbo" if turbo else ""
    need = [f"hunyuan3d-dit-v2-0{kind}/model.fp16.safetensors", f"hunyuan3d-paint-v2-0{kind}/unet/diffusion_pytorch_model.safetensors",
            "hunyuan3d-delight-v2-0/unet/diffusion_pytorch_model.safetensors"]
    return all((w / f).exists() for f in need)


def catalog_entries() -> list[dict]:
    out = []
    for turbo in (False, True):
        if not installed(turbo):
            continue
        out.append({
            "id": TURBO_ID if turbo else ID, "title": TITLE + (" Turbo" if turbo else ""), "family": "Hunyuan3D", "families": ["Hunyuan3D"],
            "description": ("The fast version: a picture becomes a textured 3D model in about half a minute."
                            if turbo else "Turns one picture into a textured 3D model in about a minute, with a little more detail than Turbo."),
            "tags": ["3D"], "date": "2025-01-21", "size": 14_700_000_000 if turbo else 14_400_000_000, "vram": None, "usage": 0,
            "user": False, "recommended": True, "rank": 0, "supported": True, "problems": [], "files": [],
            "kind": "3d", "task": "i23d", "needs_image": "required", "image_count": 1, "engine": "hunyuan3d",
            "params": {"seed": {"default": 0}, "image": {"default": None}, "detail": {"default": 384, "options": list(DETAIL)},
                       "faces": {"default": 40_000, "options": list(FACES)}, "texture_size": {"default": 2048, "options": list(TEXTURES)}},
        })
    return out


def settings(values: dict) -> dict:
    """The run's settings, each kept to what the model can do."""
    def pick(key, default, lo, hi):
        v = values.get(key)
        return default if v in (None, "") else max(lo, min(hi, int(v)))
    return {"detail": pick("detail", 384, 128, 512), "faces": pick("faces", 40_000, 1_000, 100_000),
            "texture_size": pick("texture_size", 2048, 512, 4096)}


async def make(image: Path, out: Path, turbo: bool, seed: int, opts: dict, on_progress=None) -> dict:
    """Make one model; writes `out` (a GLB) and returns what the run reported."""
    d = folder()
    if not installed(turbo):
        raise scripts3d.ScriptError(f"{TITLE} isn't installed (expected a hunyuan3d folder next to ComfyUI).")
    args = ["--home", str(d), "--image", str(image), "--output", str(out), "--seed", str(seed),
            "--detail", str(opts["detail"]), "--faces", str(opts["faces"]), "--texture-size", str(opts["texture_size"])]
    if turbo:
        args.append("--turbo")
    return await scripts3d.run(TITLE, system.venv_python(d), SCRIPT, args, out, on_progress)
