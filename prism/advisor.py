"""The start-up helper: look at this computer and suggest models that suit it.

It reads the graphics card (name, memory), system memory, free disk space where models go and
the processor, picks a tier from the graphics memory and suggests one good model per job (chat,
pictures, editing, video, 3D, sound...), marking the ones already installed. Media models are
ComfyUI templates (downloaded with /api/media/download), chat models come from Ollama
(/api/llm/pull).
"""

from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path

from . import config, procs

# (job, what it's for, chat model or template id, why) per tier; the first template id that exists is used
TIERS = {
    "none": {
        "label": "No NVIDIA graphics card found",
        "summary": "Prism can chat on the processor, slowly. Pictures, video and 3D need an NVIDIA card, "
                   "or a cloud GPU (Settings → Cloud GPU).",
        "picks": [
            ("chat", "Chat", "llm:qwen3.5:4b", "Small enough to run on the processor"),
        ],
    },
    "small": {
        "label": "Entry graphics card (under 8 GB)",
        "summary": "Good for chat with small models and quick pictures. Video and 3D will be slow or won't fit.",
        "picks": [
            ("chat", "Chat", "llm:gemma4:e4b", "Fits beside the picture models"),
            ("edit", "Edit pictures", "image_flux2_klein_image_edit_4b_distilled", "Small, fast editing model"),
            ("background", "Remove backgrounds", "utility_birefnet_remove_background", "Tiny and quick"),
        ],
    },
    "mid": {
        "label": "Mid-range graphics card (8 to 12 GB)",
        "summary": "Runs good chat models, fast picture models and 3D. Video works with the lighter models.",
        "picks": [
            ("chat", "Chat", "llm:qwen3.5:9b", "Smart and fits on the card"),
            ("image", "Make pictures", "image_z_image_turbo_int8", "Fast and sharp, in under 10 s"),
            ("edit", "Edit pictures", "image_flux2_klein_image_edit_4b_distilled", "Quick edits that keep the rest of the picture"),
            ("3d", "3D models", "3d_hunyuan3d-v2.1", "Turns a picture into a textured model"),
            ("sound", "Sound effects", "audio_stable_audio_3_small_sfx", "Effects and short music"),
            ("upscale", "Upscale", "utility_seedvr2_3b_int8_upscale_image", "Sharper, bigger pictures"),
            ("background", "Remove backgrounds", "utility_birefnet_remove_background", "Tiny and quick"),
        ],
    },
    "high": {
        "label": "High-end graphics card (12 to 20 GB)",
        "summary": "Runs almost everything: the best picture models, video with sound, detailed 3D.",
        "picks": [
            ("chat", "Chat", "llm:qwen3.6:35b", "A large, fast mixture-of-experts model; part of it runs from system memory"),
            ("image", "Make pictures", "image_moss_image_t2i", "Prism's default: very detailed, follows long prompts"),
            ("edit", "Edit pictures", "image_fibo2_edit_turbo_pe", "The best editor here, in about 30 s"),
            ("video", "Make video", "video_minimax_h3_t2v", "Video with sound from a description"),
            ("animate", "Animate a picture", "video_minimax_h3_i2v", "Brings a still picture to life"),
            ("3d", "3D models", "3d_trellis2_image_to_model", "Detailed, textured models from a picture"),
            ("sound", "Sound effects", "audio_stable_audio_3_small_sfx", "Effects and short music"),
            ("upscale", "Upscale", "utility_seedvr2_3b_int8_upscale_image", "Sharper, bigger pictures"),
            ("background", "Remove backgrounds", "utility_birefnet_remove_background", "Tiny and quick"),
        ],
    },
    "top": {
        "label": "Top graphics card (20 GB or more)",
        "summary": "Runs everything at full quality, including the biggest chat and video models.",
        "picks": [
            ("chat", "Chat", "llm:qwen3.6:27b", "A strong dense model that fits on the card"),
            ("image", "Make pictures", "image_moss_image_t2i", "Prism's default: very detailed, follows long prompts"),
            ("edit", "Edit pictures", "image_fibo2_edit_dev_pe", "The best editor here, full quality"),
            ("video", "Make video", "video_minimax_h3_t2v", "Video with sound from a description"),
            ("animate", "Animate a picture", "video_ltx2_5_i2v", "Long, smooth clips from a picture"),
            ("3d", "3D models", "3d_trellis2_image_to_model", "Detailed, textured models from a picture"),
            ("sound", "Sound effects", "audio_stable_audio_3_small_sfx", "Effects and short music"),
            ("upscale", "Upscale", "utility_seedvr2_7b_int8_upscale_image", "The sharper upscaler"),
            ("background", "Remove backgrounds", "utility_birefnet_remove_background", "Tiny and quick"),
        ],
    },
}
LLM_SIZES = {"qwen3.5:4b": 3.4e9, "gemma4:e4b": 9.6e9, "qwen3.5:9b": 6.6e9, "qwen3.6:35b": 24e9, "qwen3.6:27b": 17e9}


def tier_for(vram_gb: float | None) -> str:
    if not vram_gb:
        return "none"
    if vram_gb < 7.5:
        return "small"
    if vram_gb < 11.5:
        return "mid"
    if vram_gb < 20:
        return "high"
    return "top"


def _cpu() -> dict:
    name = platform.processor() or ""
    try:
        for line in open("/proc/cpuinfo"):
            if line.startswith("model name"):
                name = line.split(":", 1)[1].strip()
                break
    except Exception:
        pass
    return {"name": name or platform.machine(), "cores": os.cpu_count() or 0}


def _disk() -> dict:
    where = Path(config.get("comfy_dir") or config.DATA)
    try:
        u = shutil.disk_usage(where)
        return {"path": str(where), "free": u.free, "total": u.total}
    except Exception:
        return {"path": str(where), "free": 0, "total": 0}


async def scan() -> dict:
    """The computer, its tier, and one suggestion per job with whether it's installed."""
    from . import ollama
    from .catalog import catalog, file_index
    gpu = await procs.gpu_info()
    g = (gpu.get("gpus") or [None])[0]
    vram = (g["vram_total"] / 1024) if g and g.get("vram_total") else None
    ram = procs.ram_info()
    ram_gb = (ram.get("total") or 0) / 2**30
    tier = tier_for(vram)
    # the big mixture-of-experts chat model needs room in system memory too
    picks = [p for p in TIERS[tier]["picks"]]
    if tier == "high" and ram_gb < 32:
        picks = [("chat", "Chat", "llm:qwen3.5:9b", "Smart and fits on the card") if p[0] == "chat" else p for p in picks]

    try:
        have_llm = {m["name"] for m in (await ollama.list_models())}
    except Exception:
        have_llm = set()
    entries = {e["id"]: e for e in catalog.list(file_index())}
    out = []
    for job, label, ref, why in picks:
        if ref.startswith("llm:"):
            name = ref[4:]
            base = name.split(":")[0]
            installed = name in have_llm or any(h.split(":")[0] == base for h in have_llm)
            out.append({"job": job, "label": label, "kind": "llm", "id": name, "name": name, "why": why,
                        "size": LLM_SIZES.get(name, 0), "installed": installed,
                        # any chat model you already have counts: no need to suggest a second one
                        "covered": bool(have_llm)})
            continue
        e = entries.get(ref)
        if not e:
            continue
        # anything already installed for the same job covers it
        covered = any(x["ready"] and x.get("task") and x.get("task") == e.get("task") and x.get("kind") == e.get("kind") for x in entries.values())
        out.append({"job": job, "label": label, "kind": "template", "id": ref, "name": e["title"], "why": why,
                    "size": 0 if e["ready"] else e.get("size") or 0,  # at most: files other models share are already here
                    "installed": bool(e["ready"]), "covered": covered})
    need = sum(s["size"] for s in out if not s["installed"] and not s["covered"])
    disk = _disk()
    return {
        "gpu": {"name": g["name"], "vram_gb": round(vram, 1)} if g else None,
        "ram_gb": round(ram_gb, 1), "cpu": _cpu(), "disk": disk, "os": f"{platform.system()} {platform.release()}",
        "tier": tier, "tier_label": TIERS[tier]["label"], "summary": TIERS[tier]["summary"],
        "suggestions": out, "download_size": need, "fits_disk": need < disk["free"] * 0.9,
    }
