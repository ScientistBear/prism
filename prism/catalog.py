"""Image and video models, built from ComfyUI's official workflow templates.

Every open template that ships with ComfyUI names the exact model files it loads and where
to download them. Prism converts each template to an API prompt once, finds its knobs
(prompt, size, seed, steps, duration, input image) and offers it as a model you can
download with one click and then use from the Image, Video and 3D tabs or from chat.
"""

from __future__ import annotations

import glob
import json
import logging
import os
import re
from pathlib import Path

from . import config, workflow as W

log = logging.getLogger("prism.catalog")

CATEGORIES = {"Image": "image", "Video": "video", "Image Tools": "image-tool", "Video Tools": "video-tool"}
CATEGORY_TYPES = {"audio": "audio", "3d": "3d"}  # their titles change between ComfyUI versions ("Audio", then "Music & SFX")

# Templates holding two models behind a switch, offered as one entry per model. `set` gives primitive
# values by node title. The Pixal3D/TRELLIS.2 template starts on Pixal3D.
VARIANTS = {
    "3d_pixal3d_trellis2_image_to_model": [
        {"id": "3d_trellis2_image_to_model", "title": "TRELLIS.2: Image to 3D Model", "family": "TRELLIS.2",
         "description": "Microsoft TRELLIS.2 (4B): turn one picture into a fully textured 3D model (GLB with PBR materials).",
         "set": {"Boolean (Switch to Trellis2)": True}},
        {"id": "3d_pixal3d_trellis2_image_to_model", "title": "Pixal3D: Image to 3D Model", "family": "Pixal3D",
         "set": {"Boolean (Switch to Trellis2)": False}},
    ],
    # Stability's sound-effect model runs in the same workflow as Medium: only its checkpoint differs.
    # `files` swaps a file name everywhere in the workflow, download link included.
    "audio_stable_audio_3_medium": [
        None,
        {"id": "audio_stable_audio_3_small_sfx", "title": "Stable Audio 3.0 Small SFX", "family": "Stable Audio 3 Small SFX",
         "description": "Stability's sound-effect model (459M): effects, one-shots and short ambiences, fast enough for a CPU. "
                        "Medium is better at music; this one is made for sound effects.",
         "files": {"stable_audio_3_medium.safetensors": "stable_audio_3_small_sfx.safetensors"},
         "size": 2_270_000_000 + 1_190_000_000 + 4_548_221_488, "set": {}},
    ],
}
DIR_ALIASES = {"diffusion_models": ["diffusion_models", "unet"], "unet": ["unet", "diffusion_models"],
               "text_encoders": ["text_encoders", "clip"], "clip": ["clip", "text_encoders"]}

# Good starting points for a 16 GB card, in the order they're suggested.
WORKFLOWS = config.ROOT / "workflows"

RECOMMENDED = [
    # Turbo first: nearly the same edits as Dev here in about 30 s instead of 2 minutes
    "image_fibo2_edit_turbo_pe", "image_fibo2_edit_dev_pe",
    "audio_stable_audio_3_small_sfx", "audio_stable_audio_3_medium", "audio_ace_music_flash",
    "image_z_image_turbo_int8", "image_qwen_image_2_1_t2i", "image_krea2_turbo_t2i_int8",
    "image_flux2_klein_text_to_image", "image_flux2_klein_image_edit_4b_distilled",
    "image_moss_image_t2i", "video_minimax_h3_t2v", "video_minimax_h3_i2v", "3d_trellis2_image_to_model",
    "image_qwen_image_2_1_image_edit", "video_ltx2_5_t2v", "video_ltx2_5_i2v", "video_ltx2_3_t2v", "video_ltx2_3_i2v",
    "video_fastvideo_fasth3_t2v", "video_fastvideo_fasth3_i2v", "utility_kandinsky_imagesr_2_0_upscale_image", "utility_seedvr2_3b_int8_upscale_image",
    "utility_birefnet_v2_remove_background", "utility_birefnet_remove_background",
]


def _site_packages(comfy_dir: str) -> list[str]:
    return glob.glob(os.path.join(comfy_dir, ".venv", "lib", "python*", "site-packages")) + \
        glob.glob(os.path.join(comfy_dir, "venv", "lib", "python*", "site-packages"))


def templates_dir() -> Path | None:
    cdir = config.get("comfy_dir")
    if not cdir:
        return None
    for sp in _site_packages(cdir):
        p = Path(sp) / "comfyui_workflow_templates_json" / "templates"
        if (p / "index.json").exists():
            return p
    for sp in _site_packages(cdir):
        p = Path(sp) / "comfyui_workflow_templates" / "templates"
        if (p / "index.json").exists():
            return p
    return None


def thumbnail_path(name: str) -> Path | None:
    cdir = config.get("comfy_dir")
    if not cdir:
        return None
    for sp in _site_packages(cdir):
        for ext in ("webp", "png", "jpg", "mp4", "webm"):
            hits = glob.glob(os.path.join(sp, "comfyui_workflow_templates*", "templates", f"{name}-1.{ext}"))
            if hits:
                return Path(hits[0])
    return None


def models_root() -> Path:
    return Path(config.get("comfy_dir") or ".") / "models"


def file_index() -> dict[str, list[Path]]:
    """basename -> paths of every model file ComfyUI can see."""
    idx: dict[str, list[Path]] = {}
    root = models_root()
    if not root.exists():
        return idx
    for dirpath, _dirs, files in os.walk(root, followlinks=True):
        for f in files:
            if f.endswith((".part", ".json", ".yaml", ".txt", ".md")) or f.startswith("put_"):
                continue
            idx.setdefault(f, []).append(Path(dirpath) / f)
    return idx


def is_present(directory: str, name: str, idx: dict) -> bool:
    root = models_root()
    for d in DIR_ALIASES.get(directory, [directory]):
        if (root / d / name).exists():
            return True
    base = name.split("/")[-1]
    for p in idx.get(base, []):
        rel = p.relative_to(root).parts
        if rel and rel[0] in DIR_ALIASES.get(directory, [directory]):
            return True
    return False


# The longest clip each video family is made for (the Video tab warns past it; up to 60 s can still be asked for).
MAX_SECONDS = {"minimax h3": 15, "ltx": 20, "hunyuan": 10, "wan": 10, "kandinsky": 10}


def max_seconds(family: str) -> int:
    f = (family or "").lower()
    return next((v for k, v in MAX_SECONDS.items() if k in f), 10)


def _task(tags: list[str], kind: str, needs_image: str) -> str:
    t = {x.lower() for x in tags}
    if kind == "audio":  # sound effects and general audio, songs, or anything else (covers, edits)
        if "text to audio" in t:
            return "sound"
        if any("music" in x or "song" in x for x in t) and not any("cover" in x or "edit" in x for x in t):
            return "music"
        return "audio-other"
    if kind == "3d":
        return "i23d" if needs_image != "none" else "t23d"
    if kind == "video" and "video edit" in t and "inpainting" not in t:
        return "vedit"  # change a video by describing it (Capybara, Bernini-R relighting)
    if "image edit" in t or "style reference" in t:
        return "edit"
    if any("upscale" in x for x in t):
        return "upscale"
    if any("remove background" in x for x in t):
        return "background"
    if "image to video" in t or "flf2v" in t or "reference to video" in t:
        return "i2v"
    if "text to video" in t:
        return "t2v" if needs_image != "required" else "i2v"
    if "text to image" in t:
        return "t2i"
    if kind == "video":
        return "video-other"
    return "image-other" if needs_image == "required" else "t2i"


class Catalog:
    def __init__(self):
        self.entries: dict[str, dict] = {}
        self.flats: dict[str, tuple] = {}
        self._sig = None
        # borrowing another computer's GPU (borrow.py): its models, as its Prism listed them
        self.remote: dict[str, dict] | None = None

    @property
    def entries(self) -> dict[str, dict]:
        return self.remote if self.remote is not None else self._local

    @entries.setter
    def entries(self, value: dict[str, dict]):
        self._local = value

    def _signature(self, oi) -> tuple:
        td = templates_dir()
        uw = Path(config.get("comfy_dir") or ".") / "user" / "default" / "workflows"
        user_files = tuple(sorted((p.name, p.stat().st_mtime) for p in uw.glob("*.json"))) if uw.exists() else ()
        own = tuple(sorted((p.name, p.stat().st_mtime) for p in WORKFLOWS.glob("*.json")))
        return (str(td), td.stat().st_mtime if td else 0, len(oi or {}), user_files, own)

    def build(self, object_info: dict):
        sig = self._signature(object_info)
        if sig == self._sig and self._local:
            return
        self.entries, self.flats = {}, {}
        td = templates_dir()
        index = []
        if td:
            try:
                index = json.loads((td / "index.json").read_text(encoding="utf-8"))
            except Exception:
                index = []
            # official workflows newer than the installed template package (workflows/), until it has them itself
            have = {t.get("name") for cat in index for t in cat.get("templates", [])}
            try:
                for cat in json.loads((WORKFLOWS / "index.json").read_text(encoding="utf-8")):
                    index.append({**cat, "dir": WORKFLOWS, "templates": [t for t in cat["templates"] if t["name"] not in have]})
            except Exception:
                log.warning("workflows/index.json could not be read")
            for cat in index:
                kind = CATEGORIES.get(cat.get("title")) or CATEGORY_TYPES.get(cat.get("type"))
                if not kind:
                    continue
                for t in cat.get("templates", []):
                    if t.get("openSource") is False:
                        continue
                    try:
                        wf = json.loads(((cat.get("dir") or td) / f"{t['name']}.json").read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    for v in VARIANTS.get(t["name"], [None]):
                        if v is None:
                            self._add(t["name"], wf, object_info, meta=t, kind_hint=kind)
                        else:
                            m = {**t, "title": v["title"], "models": [v["family"], *(t.get("models") or [])],
                                 "description": v.get("description") or t.get("description", "")}
                            if v.get("size"):
                                m["size"] = v["size"]
                            text = json.dumps(wf)
                            for old, new in (v.get("files") or {}).items():
                                text = text.replace(old, new)
                            self._add(v["id"], json.loads(text), object_info, meta=m, kind_hint=kind, overrides=v["set"] or None)
        uw = Path(config.get("comfy_dir") or ".") / "user" / "default" / "workflows"
        if uw.exists():
            for p in sorted(uw.glob("*.json")):
                try:
                    wf = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if "nodes" not in wf:
                    continue
                official = next((t for c in index for t in c.get("templates", []) if t.get("name") == p.stem), None)
                meta = {"title": p.stem.replace("_", " "), "tags": [], "models": ["My workflows"]}
                if official:
                    meta = {**official, "title": f"{official.get('title', p.stem)} (your workflow)", "size": 0, "usage": 0}
                self._add("user:" + p.stem, wf, object_info, meta=meta, kind_hint=None)
        from . import sfx  # MOSS-SoundEffect runs outside ComfyUI but is offered like any Sound model
        if sfx.installed():
            self._local[sfx.ID] = sfx.catalog_entry()
        from . import hi3d  # so does the Hi3D refiner (its own Python environment)
        if hi3d.installed():
            self._local[hi3d.ID] = hi3d.catalog_entry()
        from . import hunyuan3d  # and Hunyuan3D 2.0, whose textures ComfyUI can't make
        for e in hunyuan3d.catalog_entries():
            self._local[e["id"]] = e
        self._sig = sig

    def _add(self, tid: str, wf: dict, oi: dict, meta: dict, kind_hint: str | None, overrides: dict | None = None):
        entry = {
            "id": tid,
            "title": meta.get("title") or tid,
            "description": meta.get("description", ""),
            "tags": [x for x in meta.get("tags", []) if x not in ("Image", "Video")],
            "family": (meta.get("models") or ["Other"])[0],
            "families": meta.get("models") or [],
            "date": meta.get("date", ""),
            "size": meta.get("size") or 0,
            "vram": meta.get("vram"),
            "usage": meta.get("usage", 0),
            "user": tid.startswith("user:"),
            "recommended": tid in RECOMMENDED,
            "rank": RECOMMENDED.index(tid) if tid in RECOMMENDED else 999,
            "supported": False,
            "problems": [],
        }
        try:
            flat = W.convert(wf, oi)
            for n in flat.prompt.values():  # a variant: fix its switches
                title = (n.get("_meta") or {}).get("title", "")
                if overrides and title in overrides and "value" in n["inputs"]:
                    n["inputs"]["value"] = overrides[title]
            if overrides:  # the pinned branch only: no files for the branch this entry never runs
                flat.prompt = W.resolve_switches(flat.prompt, oi)
            problems = W.validate(flat.prompt, oi)
            if not flat.prompt:
                problems = ["nothing to run"]
            paid = sorted({n["class_type"] for n in flat.prompt.values() if (oi.get(n["class_type"]) or {}).get("api_node")})
            if paid:  # these call a paid online service through Comfy's account, not this computer
                problems = [f"uses an online service ({', '.join(paid[:3])})"]
        except W.ConvertError as e:
            flat, problems = None, [str(e)]
        except Exception as e:  # noqa: BLE001
            log.warning("template %s failed to convert: %s", tid, e)
            flat, problems = None, [f"conversion failed: {e}"]
        if flat is not None and not problems:
            params = W.find_params(flat, oi)
            # Steps that are switched off and that Prism has no setting for never run, but ComfyUI would still want
            # their models (MiniMax H3's optional upscaler): leave them out.
            offered = {fid for p in params.values() for fid, _ in p.targets}
            slim = W.resolve_switches(flat.prompt, oi, keep_ids=offered)
            if len(slim) < len(flat.prompt):
                flat.prompt = slim
                params = W.find_params(flat, oi)
            kind = W.output_kind(flat)
            if kind_hint in ("image-tool", "video-tool"):
                kind = kind if kind in ("image", "video") else kind_hint.split("-")[0]
            images = [fid for fid in flat.prompt if flat.prompt[fid]["class_type"] in W.IMAGE_LOADERS]
            videos = [fid for fid in flat.prompt if flat.prompt[fid]["class_type"] == "LoadVideo"]
            needs_image = "required" if images else ("optional" if any(_is_loadimage(wf, fid) for fid in flat.bypassed_images) else "none")
            reqs = W.model_requirements(flat)
            known = {r["name"] for r in reqs}
            for fid, name, fn in W.model_inputs(flat, oi):
                if fn not in known and not fn.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".mp4", ".wav", ".mp3")):
                    reqs.append({"name": fn, "directory": _guess_dir(flat.prompt[fid]["class_type"], name), "url": None})
                    known.add(fn)
            entry.update({
                "supported": kind in ("image", "video", "3d", "audio"),
                "kind": kind,
                "needs_image": needs_image,
                "image_count": max(len(images), 1 if needs_image == "optional" else 0),
                "needs_video": "required" if videos else "none",
                "image_labels": W.image_labels(flat, params["image"].targets) if "image" in params and len(params["image"].targets) > 1 else None,
                "params": {k: {"default": _jsonable(v.default)} for k, v in params.items()},
                "files": reqs,
            })
            if kind == "video" and "length" in params:
                entry["max_seconds"] = max_seconds(entry.get("family", ""))
            if kind == "audio" and "ace music" in entry["family"].lower():
                entry["max_seconds"] = 600
            if "category" in params:  # a combo's choices (Stable Audio: Music, Instrument, SFX, One-shot)
                entry["params"]["category"]["options"] = _combo_options(flat, params["category"].targets)
            entry["task"] = _task(entry["tags"], kind, needs_image)
            if entry["task"] == "sound" and any(f in " ".join(entry["families"]).lower() for f in ("ace-step", "yue", "music")):
                entry["task"] = "music"  # song models tagged plain "Text to Audio"
            self.flats[tid] = (flat, params, wf)
        else:
            entry["problems"] = problems[:5]
            entry["kind"] = kind_hint or "other"
        self._local[tid] = entry

    def status(self, entry: dict, idx: dict) -> dict:
        if self.remote is not None and entry.get("id") in self.remote:
            return self.remote[entry["id"]]  # already checked on the other computer
        files = []
        for f in entry.get("files", []):
            present = is_present(f.get("directory") or "", f["name"], idx)
            files.append({**f, "present": present})
        missing = [f for f in files if not f["present"]]
        return {**entry, "files": files, "ready": entry["supported"] and not missing,
                "missing": len(missing), "downloadable": all(f.get("url") for f in missing)}

    def list(self, idx: dict | None = None) -> list[dict]:
        idx = idx if idx is not None else file_index()
        return [self.status(e, idx) for e in self.entries.values()]

    def get(self, tid: str) -> dict | None:
        e = self.entries.get(tid)
        return self.status(e, file_index()) if e else None


def _combo_options(flat, targets) -> list[str]:
    for fid, _ in targets:
        node = flat.ui_nodes.get(fid) or {}
        wv = node.get("widgets_values") or []
        opts = [w for w in wv[1:] if isinstance(w, str) and w]
        if opts:
            return list(dict.fromkeys(opts))
    return []


def _is_loadimage(wf: dict, fid: str) -> bool:
    # bypassed loaders are recorded by flat id; look the node type up
    parts = fid.split(":")
    nodes = wf.get("nodes", [])
    sgs = {s["id"]: s for s in (wf.get("definitions") or {}).get("subgraphs", [])}
    node = None
    for p in parts:
        node = next((n for n in nodes if str(n["id"]) == p), None)
        if node is None:
            return False
        if node["type"] in sgs:
            nodes = sgs[node["type"]].get("nodes", [])
    return bool(node) and node["type"] == "LoadImage"


def _guess_dir(class_type: str, input_name: str) -> str:
    c = class_type.lower()
    if "vae" in c:
        return "vae"
    if "lora" in c:
        return "loras"
    if "clip" in c or "textencoder" in c:
        return "text_encoders"
    if "checkpoint" in c:
        return "checkpoints"
    if "upscale" in c:
        return "upscale_models"
    if "unet" in c or "diffusion" in c:
        return "diffusion_models"
    return input_name.replace("_name", "") + "s"


def _jsonable(v):
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return None


def safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)[:80]


catalog = Catalog()
