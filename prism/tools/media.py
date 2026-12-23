"""Image and video generation tools backed by ComfyUI templates."""

from __future__ import annotations

import math

from ..catalog import catalog, file_index
from ..generate import generator, media_path
from . import Ctx, Tool, ToolResult, obj

ASPECTS = ["1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9", "4:5"]


def _ready(tasks: set[str]) -> list[dict]:
    idx = file_index()
    out = []
    for e in catalog.entries.values():
        if e.get("supported") and e.get("task") in tasks:
            st = catalog.status(e, idx)
            if st["ready"]:
                out.append(st)
    out.sort(key=lambda e: (e["user"], e["rank"], e["title"]))
    return out


def _model_choices(entries: list[dict]) -> str:
    return "; ".join(f"'{e['id']}' = {e['title']}" for e in entries[:12])


def _pick(entries: list[dict], wanted: str | None, default_id: str | None) -> dict | None:
    if wanted:
        w = wanted.lower()
        for e in entries:
            if e["id"].lower() == w:
                return e
        for e in entries:
            if w in e["id"].lower() or w in e["title"].lower() or w in e["family"].lower():
                return e
    if default_id:
        for e in entries:
            if e["id"] == default_id:
                return e
    return entries[0] if entries else None


def _size(entry: dict, aspect: str | None, w: int | None, h: int | None) -> tuple[int | None, int | None]:
    if w and h:
        return int(w), int(h)
    p = entry.get("params", {})
    dw = (p.get("width") or {}).get("default")
    dh = (p.get("height") or {}).get("default")
    if not isinstance(dw, (int, float)) or not isinstance(dh, (int, float)):
        return None, None
    if not aspect:
        return int(dw), int(dh)
    try:
        a, b = (float(x) for x in aspect.split(":"))
    except ValueError:
        return int(dw), int(dh)
    area = dw * dh
    width = math.sqrt(area * a / b)
    return int(round(width)), int(round(area / width))


def _aspect_of(path) -> str | None:
    try:
        from PIL import Image
        with Image.open(path) as im:
            w, h = im.size
        return f"{w}:{h}"
    except Exception:
        return None


def _progress(ctx: Ctx):
    def cb(job):
        ctx.emit({"type": "tool_progress", "part_id": ctx.part_id, "progress": job.progress, "stage": job.stage, "preview": job.preview})
    return cb


async def _run(ctx: Ctx, entry: dict, values: dict, images=None, count: int = 1) -> ToolResult:
    results, errors, seeds = [], [], []
    for i in range(count):
        if ctx.cancel.is_set():
            break
        v = dict(values)
        if v.get("seed") is not None and i:
            v["seed"] = int(v["seed"]) + i
        job = await generator.run(entry["id"], v, images=images, source="chat", on_event=_progress(ctx))
        if job.status != "done":
            errors.append(job.error or job.status)
            break
        results.extend(job.results)
        seeds.append(job.params.get("seed"))
    if not results:
        return ToolResult(f"Generation failed: {'; '.join(errors) or 'unknown error'}", error=True)
    ids = ", ".join(r["id"] for r in results)
    dims = f"{results[0].get('width')}x{results[0].get('height')}" if results[0].get("width") else ""
    kind = results[0]["kind"]
    text = (f"Created {len(results)} {kind}{'s' if len(results) > 1 else ''} with {entry['title']}"
            f"{' at ' + dims if dims else ''} (seed {', '.join(str(s) for s in seeds if s is not None)}). "
            f"ID: {ids}. It is already displayed to the user, so don't link it. "
            f"You have not seen the result, so don't describe details beyond what you asked for; "
            f"briefly say what you made and offer to adjust it. Use this ID to edit it or turn it into a video.")
    if errors:
        text += f" Some generations failed: {'; '.join(errors)}"
    return ToolResult(text, media=results, display={"kind": "media", "model": entry["title"]})


async def generate_image(args: dict, ctx: Ctx) -> ToolResult:
    entries = _ready({"t2i"})
    if not entries:
        return ToolResult("No text-to-image model is installed. Tell the user to download one on the Models page (Z-Image Turbo is a good start).", error=True)
    entry = _pick(entries, args.get("model"), ctx.settings.get("default_image_model"))
    w, h = _size(entry, args.get("aspect_ratio"), args.get("width"), args.get("height"))
    values = {"prompt": args.get("prompt", ""), "negative_prompt": args.get("negative_prompt"),
              "width": w, "height": h, "steps": args.get("steps"), "seed": args.get("seed")}
    count = max(1, min(int(args.get("count") or 1), 4))
    return await _run(ctx, entry, values, count=count)


async def edit_image(args: dict, ctx: Ctx) -> ToolResult:
    entries = _ready({"edit"})
    if not entries:
        return ToolResult("No image-editing model is installed. Suggest Fibo 2.0 Turbo: Image Edit from the Models page.", error=True)
    refs = args.get("images") or ([args["image"]] if args.get("image") else [])
    paths = [media_path(r) for r in refs]
    if not paths or any(p is None for p in paths):
        return ToolResult(f"Could not find image(s) {refs}. Use an ID like g_xxxx from an earlier result or an attachment ID.", error=True)
    entry = _pick(entries, args.get("model"), None)
    values = {"prompt": args.get("instruction") or args.get("prompt", ""), "seed": args.get("seed")}
    return await _run(ctx, entry, values, images=paths)


async def generate_video(args: dict, ctx: Ctx) -> ToolResult:
    start = args.get("image")
    path = media_path(start) if start else None
    if start and path is None:
        return ToolResult(f"Could not find image '{start}'.", error=True)
    if path:
        entries = [e for e in _ready({"i2v", "t2v"}) if e.get("needs_image") in ("required", "optional")]
    else:
        entries = [e for e in _ready({"t2v", "i2v"}) if e.get("needs_image") != "required"]
    if not entries:
        need = "image-to-video" if path else "text-to-video"
        return ToolResult(f"No {need} model is installed. Suggest Wan 2.2 5B (fits 16 GB) from the Models page.", error=True)
    entry = _pick(entries, args.get("model"), ctx.settings.get("default_video_model"))
    aspect = args.get("aspect_ratio")
    if path and not aspect:
        aspect = _aspect_of(path)  # keep the start frame's shape instead of stretching it
    w, h = _size(entry, aspect, None, None)
    values = {"prompt": args.get("prompt", ""), "negative_prompt": args.get("negative_prompt"),
              "width": w, "height": h, "seconds": args.get("seconds"), "seed": args.get("seed")}
    return await _run(ctx, entry, values, images=[path] if path else None)


SOUND_KINDS = {"sfx": "SFX", "effect": "SFX", "sound effect": "SFX", "one-shot": "One-shot", "oneshot": "One-shot",
               "instrument": "Instrument", "music": "Music"}


async def generate_sound(args: dict, ctx: Ctx) -> ToolResult:
    kind = SOUND_KINDS.get(str(args.get("kind") or "sfx").lower().strip(), "SFX")
    if args.get("lyrics"):
        kind = "Music"
    entries = _ready({"sound"})
    if kind == "Music":  # a song model if there is one, else Stable Audio's music mode
        entries = _ready({"music"}) + entries
    if not entries:
        return ToolResult("No sound model is installed. Suggest Stable Audio 3.0 Medium from the Models page (Sound & music).", error=True)
    sfx_model = lambda e: any(w in (e["family"] + e["title"]).lower() for w in ("sfx", "soundeffect"))
    entries.sort(key=lambda e: sfx_model(e) != (kind in ("SFX", "One-shot")))  # stable: keeps the ranking otherwise
    entry = _pick(entries, args.get("model"), None)
    seconds = args.get("seconds") or (150 if args.get("lyrics") else 0) or {"SFX": 6, "One-shot": 2, "Instrument": 12, "Music": 30}[kind]
    values = {"prompt": args.get("prompt", ""), "negative_prompt": args.get("negative_prompt"), "seconds": seconds,
              "category": kind, "lyrics": args.get("lyrics"), "seed": args.get("seed")}
    return await _run(ctx, entry, values, count=max(1, min(int(args.get("count") or 1), 4)))


async def generate_3d(args: dict, ctx: Ctx) -> ToolResult:
    ref = args.get("image")
    path = media_path(ref) if ref else None
    if path is None:
        return ToolResult(f"Could not find image '{ref}'. Turn a picture into 3D by passing its ID (g_xxxx or an attachment); "
                          "make the picture first with generate_image if there isn't one.", error=True)
    entries = [e for e in _ready({"i23d"})]
    if not entries:
        return ToolResult("No image-to-3D model is installed. Suggest TRELLIS.2 from the Models page.", error=True)
    entry = _pick(entries, args.get("model"), "3d_trellis2_image_to_model")
    return await _run(ctx, entry, {"seed": args.get("seed")}, images=[path])


async def generate_speech(args: dict, ctx: Ctx) -> ToolResult:
    from .. import tts
    text = (args.get("text") or "").strip()
    voice = args.get("voice")
    if voice:
        found = tts.find_voice(voice)  # an id, or a name as written
        if not found:
            return ToolResult(f"There's no voice called '{voice}'. Voices: {', '.join(v['name'] for v in tts.voices())}. "
                              "Or leave voice out and describe one in instruction.", error=True)
        voice = found["id"]
    model = {"breeze": "breeze2", "breeze2": "breeze2", "qwen": "qwen3", "qwen3": "qwen3"}.get(str(args.get("model") or "").lower().replace(" tts", "").replace("-tts", "").replace(" ", ""))
    try:
        item = await tts.speak_to_gallery(text, voice or ctx.settings.get("tts_voice"), args.get("instruction"), seed=args.get("seed"),
                                          source="chat", model=model, language=args.get("language"))
    except tts.TTSError as e:
        return ToolResult(str(e), error=True)
    note = f" Note: {item['note']}" if item.get("note") else ""
    return ToolResult(f"Spoke {item['duration']} s of audio ({item['id']}) with {item['model']} in the voice {item['params'].get('voice')}. "
                      f"It plays in the chat.{note}", media=[item], display={"kind": "media", "model": item["model"]})


def tools() -> list[Tool]:
    t2i = _ready({"t2i"})
    edit = _ready({"edit"})
    vid = _ready({"t2v", "i2v"})
    out = [Tool(
        name="generate_image",
        label="Creating an image",
        icon="image",
        description=("Generate images with the local image models. Write a detailed, vivid prompt in English: subject, setting, "
                     "composition, lighting, colour, style/medium, camera and lens. "
                     + (f"Installed models: {_model_choices(t2i)}." if t2i else "No image model installed yet; calling this tells you which to suggest.")),
        parameters=obj({
            "prompt": {"type": "string", "description": "Detailed description of the image."},
            "negative_prompt": {"type": "string", "description": "Things to avoid (optional, ignored by some models)."},
            "aspect_ratio": {"type": "string", "enum": ASPECTS, "description": "Shape of the image (default 1:1)."},
            "model": {"type": "string", "description": "Model id to use (optional)."},
            "count": {"type": "integer", "description": "How many variations, 1-4 (default 1)."},
            "seed": {"type": "integer", "description": "Seed for reproducible results (optional)."},
        }, ["prompt"]),
        run=generate_image,
    )]
    if edit or not t2i:
        out.append(Tool(
            name="edit_image",
            label="Editing an image",
            icon="wand",
            description=("Edit an existing image with an instruction (change objects, style, background, lighting, add text, combine images). "
                         "Pass the image ID (g_xxxx or an attachment ID). "
                         + (f"Installed edit models: {_model_choices(edit)}." if edit else "No edit model installed.")),
            parameters=obj({
                "image": {"type": "string", "description": "ID of the image to edit."},
                "images": {"type": "array", "items": {"type": "string"}, "description": "Several image IDs for models that combine references (optional)."},
                "instruction": {"type": "string", "description": "What to change, stated plainly."},
                "model": {"type": "string", "description": "Edit model id (optional)."},
                "seed": {"type": "integer"},
            }, ["instruction"]),
            run=edit_image,
        ))
    out.append(Tool(
        name="generate_video",
        label="Creating a video",
        icon="film",
        description=("Generate a short video clip with the local video models, from a text prompt or animating a still image (pass its ID). "
                     "Describe the subject, the motion, camera movement, lighting and style. Videos take a few minutes. "
                     + (f"Installed video models: {_model_choices(vid)}." if vid else "No video model installed yet.")),
        parameters=obj({
            "prompt": {"type": "string", "description": "What happens in the clip, including motion and camera movement."},
            "image": {"type": "string", "description": "Optional image ID (g_xxxx or attachment) to use as the first frame."},
            "seconds": {"type": "number", "description": "Length in seconds. Use what the user asks for; otherwise leave it out for the model's default (usually 5). Models are made for up to about 15 s (MiniMax H3), 20 s (LTX) or 10 s (Wan); up to 60 s can be asked for, but longer clips take much longer and can fall apart."},
            "aspect_ratio": {"type": "string", "enum": ASPECTS},
            "negative_prompt": {"type": "string"},
            "model": {"type": "string", "description": "Video model id (optional)."},
            "seed": {"type": "integer"},
        }, ["prompt"]),
        run=generate_video,
    ))
    m3d = _ready({"i23d"})
    out.append(Tool(
        name="generate_3d",
        label="Making a 3D model",
        icon="box",
        description=("Turn a picture into a textured 3D model (GLB) with the local 3D models. Pass the picture's ID; for a new object, "
                     "first make a clean picture of it with generate_image (one object, centred, plain background, whole object in view). "
                     "Takes a few minutes; the model appears in the chat and the Gallery, where it can be rotated and downloaded. "
                     + (f"Installed 3D models: {_model_choices(m3d)}." if m3d else "No 3D model installed yet.")),
        parameters=obj({
            "image": {"type": "string", "description": "ID of the picture to turn into 3D (g_xxxx or an attachment)."},
            "model": {"type": "string", "description": "3D model id (optional; TRELLIS.2 by default)."},
            "seed": {"type": "integer"},
        }, ["image"]),
        run=generate_3d,
    ))
    snd = _ready({"sound", "music"})
    if snd:
        out.append(Tool(
            name="generate_sound",
            label="Making a sound",
            icon="speaker",
            description=("Make a sound effect, a one-shot sample, an instrument part or a short piece of music with the local audio models "
                         "(not speech: use generate_speech for words). Describe the sound concretely: the source, the material, the space "
                         "and the feel (\"heavy wooden door creaking open in an empty stone hall\"). "
                         f"Installed sound models: {_model_choices(snd)}."),
            parameters=obj({
                "prompt": {"type": "string", "description": "What it should sound like."},
                "kind": {"type": "string", "enum": ["sfx", "one-shot", "instrument", "music"], "description": "Default sfx."},
                "lyrics": {"type": "string", "description": "Words to sing, for music with a song model: lines under [Verse], [Chorus] and so on. Leave out for instrumental."},
                "seconds": {"type": "number", "description": "Length in seconds (default: 6 for an effect, 2 for a one-shot, 30 for music; up to 300)."},
                "count": {"type": "integer", "description": "How many variations to make (1-4)."},
                "negative_prompt": {"type": "string"},
                "seed": {"type": "integer"},
            }, ["prompt"]),
            run=generate_sound,
        ))
    from .. import tts
    st = tts.status()
    if st["installed"]:
        names = ", ".join(v["name"] + (" (Qwen3-TTS only)" if tts.qwen_only(v) else "") for v in tts.voices())
        have = [m for m in st["models"] if m["installed"]]
        models = "; ".join(f"{m['model']} (model \"{m['id']}\"): {', '.join(x for x in m['languages'] if x != 'Auto')}" for m in have)
        out.append(Tool(
            name="generate_speech",
            label="Speaking",
            icon="sparkle",
            description=("Turn text into natural speech, saved as an audio clip the user can play. Use it when asked to say, read out, "
                         f"narrate or voice something. Speech models: {models}. The user's default is {st['model']}; leave model out "
                         "unless they ask for one or the language needs it. Breeze TTS 2 takes inline vocal events: (laugh), (sigh), (cough), "
                         f"(clears throat). Voices: {names}. Leave voice out for the user's default; use instruction to describe a new voice "
                         "or direct the delivery (for example \"whispering, nervous\")."),
            parameters=obj({
                "text": {"type": "string", "description": "Exactly what to say."},
                "voice": {"type": "string", "description": "Voice name or id (optional)."},
                "instruction": {"type": "string", "description": "Optional: describe a voice, or how to deliver the line."},
                "model": {"type": "string", "enum": [m["id"] for m in have], "description": "Optional: which speech model."},
                "language": {"type": "string", "description": "Optional, Qwen3-TTS only: the language of the text (Auto by default)."},
                "seed": {"type": "integer"},
            }, ["text"]),
            run=generate_speech,
        ))
    return out
