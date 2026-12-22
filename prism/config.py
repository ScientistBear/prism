"""Paths and persistent settings."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("PRISM_DATA", ROOT / "data")).resolve()
WEB = ROOT / "web"

CHATS_DIR = DATA / "chats"
GALLERY_DIR = DATA / "gallery"
UPLOADS_DIR = DATA / "uploads"
SANDBOX_DIR = DATA / "sandbox"
LOGS_DIR = DATA / "logs"
CACHE_DIR = DATA / "cache"
WORKSPACE_DIR = DATA / "workspace"

for _d in (DATA, CHATS_DIR, GALLERY_DIR, UPLOADS_DIR, SANDBOX_DIR, LOGS_DIR, CACHE_DIR, WORKSPACE_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def _find_comfy() -> str:
    # next to Prism, in your home folder, or ComfyUI's Windows portable build (ComfyUI_windows_portable\ComfyUI)
    for cand in (os.environ.get("PRISM_COMFY_DIR"), ROOT.parent / "ComfyUI", Path.home() / "ComfyUI",
                 ROOT.parent / "ComfyUI_windows_portable" / "ComfyUI", Path.home() / "ComfyUI_windows_portable" / "ComfyUI",
                 Path.home() / "Desktop" / "ComfyUI_windows_portable" / "ComfyUI", Path.home() / "Downloads" / "ComfyUI_windows_portable" / "ComfyUI"):
        if cand and (Path(cand) / "main.py").exists():
            return str(Path(cand).resolve())
    return ""


DEFAULTS: dict = {
    # engines
    "ollama_url": "http://127.0.0.1:11434",
    "comfy_url": "http://127.0.0.1:8188",
    "comfy_dir": _find_comfy(),
    "manage_ollama": True,
    "manage_comfy": True,
    "ollama_flash_attention": True,
    "ollama_kv_cache": "q8_0",  # f16 | q8_0 | q4_0 — smaller cache = longer context in the same VRAM
    "smart_vram": True,  # unload the LLM before generating images/video and vice versa
    # language model defaults
    "default_model": "",
    "num_ctx": 16384,
    "temperature": 0.7,
    "top_p": 0.95,
    "keep_alive": "15m",
    "think": True,
    "think_effort": "medium",  # low | medium | high, for models whose template takes a reasoning effort
    "auto_compact": True,  # summarise older context when a conversation outgrows the window
    "max_tool_rounds": 16,
    "code_max_tool_rounds": 40,
    "system_prompt": "",
    # tools
    "search_backend": "auto",
    "searxng_url": "",
    "shell_approval": "ask",  # ask | auto
    "python_approval": "auto",
    "workspace": str(WORKSPACE_DIR),
    # media
    "default_image_model": "",
    "tts_model": "breeze2",  # breeze2 (Breeze TTS 2) | qwen3 (Qwen3-TTS) | zonos3 (ZONOS3-Mini)
    "tts_voice": "narrator-warm",  # voice for Read aloud and Chat
    "tts_port": 7861,  # Breeze TTS 2's speech server
    "qwen_tts_port": 7862,  # Qwen3-TTS's speech server
    "zonos_tts_port": 7864,  # ZONOS3-Mini's speech server (7863 is MOSS sound effects)
    "tts_idle_minutes": 10,  # the speech engine gives its graphics memory back after this long unused
    "default_video_model": "",
    "hf_token": "",
    "download_connections": 8,
    # remote access: the HTTPS port Prism gets on your tailnet (never 443/8443/10000, which Funnel can make public)
    "remote_port": 8420,
    "auto_update": True,
    # lend this computer's GPU to your other computers over Tailscale (share.py)
    "share_on": False,
    "share_key": "",
    "share_chat": True,
    "share_media": True,
    # or use another computer's GPU (borrow.py)
    "borrow_on": False,
    "borrow_url": "",        # https://<that machine>.<tailnet>.ts.net:<port>
    "borrow_key": "",
    "borrow_name": "",
    "borrow_chat": True,
    "borrow_media": True,  # update from GitHub by itself, while nothing is running
    "welcomed": False,  # the start-up helper (hardware scan, suggested models, tour) has been seen
    # cloud GPU (RunPod): your own account and key; one pod that runs ComfyUI and Ollama
    "runpod_api_key": "",
    "cloud_on": False,          # use the cloud GPU (it starts when needed and stops when idle)
    "cloud_media": True,        # pictures, video and 3D (ComfyUI) run there
    "cloud_chat": False,        # and chat models (Ollama)
    "cloud_gpu": "",
    "cloud_type": "SECURE",     # SECURE (data centres) or COMMUNITY (cheaper, less reliable)
    "cloud_disk_gb": 100,       # its disk for models; kept (and billed) while it's stopped
    "cloud_idle_minutes": 20,   # stop after this long with nothing to do
    "cloud_max_hours": 6,       # and at the latest this long after it starts
    "cloud_image": "runpod/pytorch:1.0.2-cu1281-torch280-ubuntu2404",
    "cloud_pod_id": "",
    "cloud_token": "",
    # Computer: an AI using the mouse and keyboard (prism/computer)
    "computer_model": "",          # a model that can see pictures; empty = the chat model if it can, else the first that can
    "computer_speed": "balanced",  # deliberate | balanced | fast (| instant): how the pointer glides and how fast it types
    "computer_instructions": "",   # your standing instructions for it (how you like things done)
    "computer_model_speed": "default",  # default | fastest (with no model picked: the smallest one that can see)
    "computer_num_ctx": 16384,     # context for a task (unless the model is already loaded with another size)
    "computer_voice": "off",       # off | system: it says what it's doing out loud
    "computer_listen": True,       # Ctrl+Space (or the mic) listens when speech recognition is set up
    "computer_talk": "keep",       # keep (one request after another, also while it works) | once
    "computer_bar": True,          # show the Computer bar (orb, status, notes and drawings) on the screen it uses
    "computer_shortcut": "Ctrl+Space",  # opens the bar's panel (KDE and Windows)
    "computer_confirm": "risky",   # risky (sending, buying, deleting for good) | every (each action) | never
    "computer_detail": "fast",     # fast (1280 px screenshots) | sharp (1600 px)
    "computer_sees": "video",      # video (it watches the screen; Qwen models) | pictures (one screenshot a step)
    "computer_think": False,       # let the model think before each step (slower)
    "computer_max_steps": 60,
    "computer_idle_minutes": 3,    # close the screen session after this long unused
    "computer_port": 7865,         # the Linux screen helper (engines/screen_portal.py)
    # appearance (the UI reads these)
    "appearance": {
        "theme": "dark",
        "accent": "#7c9cff",
        "wallpaper": "aurora",
        "glass": 1.0,
        "motion": True,
        "drift": False,  # the moving background (costly: every glass panel redraws each frame)
    },
}

_lock = threading.Lock()
_path = DATA / "settings.json"


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load() -> dict:
    with _lock:
        try:
            saved = json.loads(_path.read_text(encoding="utf-8"))
        except Exception:
            saved = {}
        s = _merge(DEFAULTS, saved)
        if not s.get("comfy_dir"):
            s["comfy_dir"] = _find_comfy()
        return s


def save(patch: dict) -> dict:
    with _lock:
        try:
            saved = json.loads(_path.read_text(encoding="utf-8"))
        except Exception:
            saved = {}
        saved = _merge(saved, patch)
        tmp = _path.with_suffix(".tmp")
        tmp.write_text(json.dumps(saved, indent=2), encoding="utf-8")
        tmp.replace(_path)
    return load()


# addresses Prism uses for now without saving them (the cloud GPU's ComfyUI and Ollama while it's in use)
OVERRIDES: dict = {}


def get(key: str, default=None):
    if key in OVERRIDES:
        return OVERRIDES[key]
    return load().get(key, default)
