"""Text to speech with Breeze TTS 2 or Qwen3-TTS.

Each model has its own small speech server that Prism starts on demand on the host (where the GPU
driver is), like ComfyUI and Ollama:
- Breeze TTS 2 ships one (`python -m breeze_infer.api`); about 7.7 GB of graphics memory.
- Qwen3-TTS runs engines/qwen3_tts_server.py with the qwen3-tts folder's Python; it speaks the same
  API and keeps up to two of its three models loaded (about 4.5 GB each).
Only one runs at a time. They share the card like the other engines: other engines' memory is freed
before speech, and the speech engine is stopped when chat, image or video work needs the card, or
after it sits idle.

A request speaks one passage; long text is split at sentence ends, spoken in order and joined into
one WAV file in the gallery.

Voices:
- designed: a description ("a calm older man with a low voice"); both models design voices;
- speaker: one of Qwen3-TTS's nine built-in voices (these always speak with Qwen3-TTS);
- cloned: a short clean clip plus its exact transcript, kept in data/voices/<id>/; both models clone.
  The transcript is optional for Qwen3-TTS, which then clones from the voice's sound alone (a less
  close copy); Breeze needs it, so a voice saved without one speaks with Qwen3-TTS only.
Saving any generated clip as a voice turns a designed voice into a stable cloned one.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import time
import uuid
import wave
from pathlib import Path

import httpx

from . import config, procs

log = logging.getLogger("prism.tts")

VOICES_DIR = config.DATA / "voices"
VOICES_DIR.mkdir(parents=True, exist_ok=True)


class TTSError(Exception):
    pass


# ---------------------------------------------------------------- the models

class Backend:
    id = ""
    title = ""
    port_key = ""
    default_port = 0
    languages: list[str] = []
    cfg = False             # takes a guidance scale (Breeze: 4 to follow a description)
    events = False          # understands inline (laugh), (sigh)…
    directs_clones = False  # a cloned voice can also take a delivery instruction

    def __init__(self, engine: str):
        self.engine = procs.Engine(engine)
        self.engine.started_by_us = bool(procs._marks().get(engine))  # a server a previous Prism run started

    # where it lives
    def folder(self) -> Path | None: ...
    def weights(self) -> Path | None: ...
    def command(self) -> list[str]: ...
    def pattern(self) -> str: ...

    def python(self) -> Path | None:
        d = self.folder()
        p = d / ".venv" / "bin" / "python" if d else None
        return p if p and p.exists() else None

    def installed(self) -> bool:
        return bool(self.folder() and self.python() and self.weights())

    def port(self) -> int:
        return int(config.get(self.port_key) or self.default_port)

    def base(self) -> str:
        return f"http://127.0.0.1:{self.port()}"

    def running(self) -> bool:
        return self.engine.proc is not None and self.engine.proc.poll() is None

    def status(self) -> dict:
        d = self.folder()
        return {"id": self.id, "model": self.title, "installed": self.installed(), "dir": str(d) if d else None,
                "has_code": bool(d), "has_env": bool(self.python()), "has_weights": bool(self.weights()),
                "running": self.running(), "ours": self.engine.started_by_us, "error": self.engine.last_error,
                "languages": self.languages, "cfg": self.cfg, "events": self.events, "directs_clones": self.directs_clones}

    async def up(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=2) as c:
                return (await c.get(self.base() + "/health")).status_code == 200
        except Exception:
            return False

    async def ensure(self, wait: float = 240) -> None:
        """Start the speech server if it isn't running (loading the model takes a little while)."""
        if await self.up():
            return
        if not self.installed():
            raise TTSError(f"{self.title} isn't installed.")
        eng = self.engine
        if eng.starting and not eng.starting.done():
            await eng.starting
            return

        async def start():
            args = procs.host_cmd(self.command())
            log.info("starting %s: %s", self.title, " ".join(args))
            procs._spawn(eng, args, cwd=str(self.folder()))
            for _ in range(int(wait * 2)):
                await asyncio.sleep(0.5)
                if await self.up():
                    eng.last_error = ""
                    return
                if eng.proc and eng.proc.poll() is not None:
                    eng.last_error = f"{self.title} exited while starting; see data/logs/{eng.name}.log"
                    raise TTSError(eng.last_error)
            eng.last_error = f"{self.title} didn't come up in time; see data/logs/{eng.name}.log"
            raise TTSError(eng.last_error)

        eng.starting = asyncio.ensure_future(start())
        await eng.starting

    def stop(self) -> bool:
        """Stop the server if Prism started it, giving its graphics memory back."""
        if not self.engine.started_by_us:
            return False
        procs._kill(self.engine, self.pattern())
        self.engine.proc = None
        log.info("%s stopped", self.title)
        return True

    def form(self, text: str, instruction: str | None, cfg: float, seed: int, speaker: str | None, language: str | None) -> dict:
        data = {"text": text, "seed": str(seed)}
        if instruction:
            data["instruction"] = instruction
        return data


def _sibling(name: str, marker: str, key: str) -> Path | None:
    d = config.get(key)
    if d and Path(d, marker).exists():
        return Path(d)
    for cand in (config.ROOT.parent / name, Path(config.get("comfy_dir") or ".").parent / name):
        if (cand / marker).exists():
            return cand
    return None


class Breeze(Backend):
    id, title = "breeze2", "Breeze TTS 2"
    port_key, default_port = "tts_port", 7861
    languages = ["English", "Chinese"]
    cfg = events = directs_clones = True

    def folder(self):
        return _sibling("breeze-tts", "breeze_infer", "tts_dir")

    def weights(self):
        d = self.folder()
        w = d / "weights" / "Breeze-TTS-2" if d else None
        return w if w and (w / "config.json").exists() else None

    def command(self):
        return [str(self.python()), "-m", "breeze_infer.api", str(self.weights()), "--host", "127.0.0.1", "--port", str(self.port())]

    def pattern(self):
        return rf"^[^ ]*python[0-9.]* -m breeze_infer\.api .* --port {self.port()}"

    def form(self, text, instruction, cfg, seed, speaker, language):
        return {**super().form(text, instruction, cfg, seed, speaker, language), "cfg_scale": str(cfg)}


QWEN_KINDS = {"custom": "CustomVoice", "design": "VoiceDesign", "clone": "Base"}


class Qwen3(Backend):
    id, title = "qwen3", "Qwen3-TTS"
    port_key, default_port = "qwen_tts_port", 7862
    languages = ["Auto", "English", "Chinese", "Japanese", "Korean", "German", "French", "Russian", "Portuguese", "Spanish", "Italian"]
    SERVER = config.ROOT / "engines" / "qwen3_tts_server.py"

    def folder(self):
        return _sibling("qwen3-tts", "qwen_tts", "qwen_tts_dir")

    def kinds(self) -> list[str]:
        """Which of its three models are downloaded (built-in voices, voice design, cloning)."""
        d = self.folder()
        if not d:
            return []
        out = []
        for kind, suffix in QWEN_KINDS.items():
            for p in (d / "weights").glob(f"Qwen3-TTS-12Hz-*-{suffix}"):
                if (p / "model.safetensors").exists() and (p / "speech_tokenizer" / "model.safetensors").exists():
                    out.append(kind)
                    break
        return out

    def weights(self):
        return self.folder() / "weights" if self.kinds() else None

    def command(self):
        return [str(self.python()), str(self.SERVER), str(self.weights()), "--host", "127.0.0.1", "--port", str(self.port())]

    def pattern(self):
        return rf"^[^ ]*python[0-9.]* [^ ]*qwen3_tts_server\.py .* --port {self.port()}"

    def status(self):
        return {**super().status(), "kinds": self.kinds()}

    def form(self, text, instruction, cfg, seed, speaker, language):
        data = super().form(text, instruction, cfg, seed, speaker, language)
        if speaker:
            data["speaker"] = speaker
        data["language"] = language if language in self.languages else "Auto"
        return data


BACKENDS: dict[str, Backend] = {b.id: b for b in (Breeze("speech"), Qwen3("speech-qwen3"))}
ENGINE = BACKENDS["breeze2"].engine  # older name

_lock = asyncio.Lock()          # one speech request at a time, whichever model
_idle_task: asyncio.Task | None = None


def backend(model: str | None = None) -> Backend:
    """The requested model, else the default one, else whichever is installed."""
    for m in (model, config.get("tts_model")):
        if m in BACKENDS and BACKENDS[m].installed():
            return BACKENDS[m]
    if model in BACKENDS:
        raise TTSError(f"{BACKENDS[model].title} isn't installed.")
    for b in BACKENDS.values():
        if b.installed():
            return b
    raise TTSError("No speech model is installed (Breeze TTS 2 goes in breeze-tts/, Qwen3-TTS in qwen3-tts/, next to ComfyUI).")


def title(model: str | None = None) -> str:
    try:
        return backend(model).title
    except TTSError:
        return "Speech"


def status() -> dict:
    models = [b.status() for b in BACKENDS.values()]
    try:
        default = backend().id
    except TTSError:
        default = config.get("tts_model") if config.get("tts_model") in BACKENDS else "breeze2"
    main = next(m for m in models if m["id"] == default)
    return {**main, "installed": any(m["installed"] for m in models), "default": default, "models": models}


async def overview() -> dict:
    st = status()
    for m in st["models"]:
        m["up"] = await BACKENDS[m["id"]].up()
    return {**st, "up": any(m["up"] for m in st["models"]), "voices": voices(), "clone_without_words": can_clone_without_words()}


def stop() -> bool:
    return any([b.stop() for b in BACKENDS.values()])


def release_for_other_work() -> None:
    """Chat, image and video work call this: speech gives the card back while it's idle."""
    if not _lock.locked():
        stop()


def _schedule_idle_stop():
    global _idle_task
    minutes = float(config.get("tts_idle_minutes") or 10)
    if _idle_task and not _idle_task.done():
        _idle_task.cancel()

    async def later():
        await asyncio.sleep(minutes * 60)
        if not _lock.locked():
            stop()
    _idle_task = asyncio.ensure_future(later())


async def _free_gpu(keep: Backend):
    """Make room on the card for speech, the way image work does for itself."""
    for b in BACKENDS.values():  # the other speech model always goes: two won't fit beside each other
        if b is not keep:
            b.stop()
    from . import sfx
    sfx.release_for_other_work()
    if not config.get("smart_vram", True):
        return
    from . import ollama
    from .comfy import comfy
    try:
        await comfy.free(force=True)
    except Exception:
        pass
    try:
        for m in await ollama.running():
            await ollama.unload(m["name"])
    except Exception:
        pass


# ---------------------------------------------------------------- voices

# Designed voices that come with Prism (the model turns the description into a voice).
PRESETS = [
    {"id": "narrator-warm", "name": "Warm narrator", "instruction": "A warm, thoughtful woman in her thirties with a clear, gentle voice and a calm, unhurried storytelling delivery."},
    {"id": "narrator-deep", "name": "Deep narrator", "instruction": "A calm man in his forties with a deep, resonant voice and a steady, confident documentary-style delivery."},
    {"id": "friendly", "name": "Friendly assistant", "instruction": "A friendly young woman with a bright, natural voice, speaking conversationally with a light smile."},
    {"id": "energetic", "name": "Energetic presenter", "instruction": "An upbeat young man with an energetic, expressive voice, like a lively radio presenter."},
    {"id": "storyteller", "name": "Old storyteller", "instruction": "An elderly man with a slightly raspy, kindly voice, telling a story slowly by the fireside."},
]

# Qwen3-TTS's built-in voices (CustomVoice). Each speaks every language; their own sounds best.
QWEN_SPEAKERS = [
    ("Ryan", "Dynamic male voice with strong rhythmic drive.", "English"),
    ("Aiden", "Sunny American male voice with a clear midrange.", "English"),
    ("Vivian", "Bright, slightly edgy young female voice.", "Chinese"),
    ("Serena", "Warm, gentle young female voice.", "Chinese"),
    ("Uncle_Fu", "Seasoned male voice with a low, mellow timbre.", "Chinese"),
    ("Dylan", "Youthful Beijing male voice with a clear, natural timbre.", "Chinese, Beijing dialect"),
    ("Eric", "Lively Chengdu male voice with a slightly husky brightness.", "Chinese, Sichuan dialect"),
    ("Ono_Anna", "Playful Japanese female voice with a light, nimble timbre.", "Japanese"),
    ("Sohee", "Warm Korean female voice with rich emotion.", "Korean"),
]


def _voice_path(vid: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9_-]", "", vid)
    return VOICES_DIR / safe


def voices() -> list[dict]:
    both = [b for b in BACKENDS if BACKENDS[b].installed()] or list(BACKENDS)
    out = [{**p, "kind": "designed", "builtin": True, "models": both} for p in PRESETS]
    q = BACKENDS["qwen3"]
    if q.installed() and "custom" in q.kinds():
        out += [{"id": "qwen-" + n.lower().replace("_", "-"), "name": n.replace("_", " "), "speaker": n, "kind": "speaker",
                 "description": f"{d} Native language: {lang}.", "builtin": True, "models": ["qwen3"]} for n, d, lang in QWEN_SPEAKERS]
    for d in sorted(VOICES_DIR.iterdir(), key=lambda p: p.stat().st_mtime):
        try:
            meta = json.loads((d / "voice.json").read_text())
            out.append({**meta, "builtin": False, "models": ["qwen3"] if qwen_only(meta) else both})
        except Exception:
            continue
    return out


def qwen_only(v: dict | None) -> bool:
    """Qwen's built-in voices, and voices cloned without their words (Breeze needs the words)."""
    return bool(v) and (v.get("kind") == "speaker" or (v.get("kind") == "cloned" and not v.get("ref_text")))


def can_clone_without_words() -> bool:
    q = BACKENDS["qwen3"]
    return q.installed() and "clone" in q.kinds()


def get_voice(vid: str | None) -> dict | None:
    if not vid:
        return None
    return next((v for v in voices() if v["id"] == vid), None)


def find_voice(name_or_id: str | None) -> dict | None:
    """A voice by id, or by name the way people (and the chat model) write it."""
    if not name_or_id:
        return None
    key = re.sub(r"[\s_-]+", " ", str(name_or_id)).strip().lower()
    return get_voice(name_or_id) or next((v for v in voices() if re.sub(r"[\s_-]+", " ", v["name"]).lower() == key), None)


def add_voice(name: str, audio: bytes, transcript: str, instruction: str = "") -> dict:
    name, transcript = name.strip(), transcript.strip()
    if not name:
        raise TTSError("Give the voice a name.")
    if not transcript and not can_clone_without_words():
        raise TTSError("Add the exact words spoken in the clip: Breeze TTS 2 can't clone a voice without them.")
    vid = "v_" + uuid.uuid4().hex[:8]
    d = _voice_path(vid)
    d.mkdir(parents=True)
    (d / "ref.wav").write_bytes(audio)
    meta = {"id": vid, "name": name, "kind": "cloned", "ref_text": transcript, "instruction": instruction.strip(), "created": time.time()}
    (d / "voice.json").write_text(json.dumps(meta))
    return meta


MAX_REF_SECONDS = 20.0


def reference_from_clip(wav: bytes, segments: list | None, fallback_text: str) -> tuple[bytes, str]:
    """A clip to clone from: 5-20 s with its exact words. For a long generated clip, take its first
    passages (we know where each one is and what it says), up to about 15 s."""
    with wave.open(io.BytesIO(wav)) as w:
        rate, frames = w.getframerate(), w.readframes(w.getnframes())
        width, chans = w.getsampwidth(), w.getnchannels()
    total = len(frames) / (width * chans) / rate
    if total <= MAX_REF_SECONDS:
        return wav, fallback_text
    if not segments:
        raise TTSError(f"That clip is {total:.0f} s long; a voice needs 5 to 20 s of speech. Use a shorter clip.")
    keep = [segments[0]]
    for seg in segments[1:]:
        if seg[1] - segments[0][0] > 15:
            break
        keep.append(seg)
    start, end = int(keep[0][0] * rate), int(keep[-1][1] * rate)
    cut = frames[start * width * chans:end * width * chans]
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(chans); w.setsampwidth(width); w.setframerate(rate); w.writeframes(cut)
    return buf.getvalue(), " ".join(seg[2] for seg in keep)


def delete_voice(vid: str) -> bool:
    d = _voice_path(vid)
    if not (d / "voice.json").exists():
        return False
    for p in d.iterdir():
        p.unlink()
    d.rmdir()
    return True


# ---------------------------------------------------------------- speaking

def split_text(text: str, limit: int = 260) -> list[str]:
    """Passages short enough for one request, broken at sentence ends (or commas, as a fallback).
    About 15 s each: the first passage of a designed voice is the reference for the rest, and a
    long reference makes the cloned voice hurry."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return [text] if text else []
    sentences = re.split(r"(?<=[.!?。！？])\s+", text)
    parts, cur = [], ""
    for s in sentences:
        while len(s) > limit:  # one very long sentence: break at a comma or space
            cut = max(s.rfind(", ", 0, limit), s.rfind(" ", 0, limit))
            cut = cut if cut > limit // 2 else limit
            parts.append((cur + " " + s[:cut]).strip() if cur else s[:cut].strip())
            cur, s = "", s[cut:].lstrip(", ")
        if len(cur) + len(s) + 1 > limit:
            parts.append(cur.strip())
            cur = s
        else:
            cur = f"{cur} {s}".strip()
    if cur:
        parts.append(cur)
    return [p for p in parts if p]


def speakable(markdown: str) -> str:
    """Chat replies are Markdown: read the words, not the formatting or code."""
    t = re.sub(r"```.*?```", " (code block) ", markdown, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.M)
    t = re.sub(r"^\s*[-*+]\s+", "", t, flags=re.M)
    t = re.sub(r"^\s*\|.*\|\s*$", "", t, flags=re.M)
    t = re.sub(r"[*_~>#|]", "", t)
    return re.sub(r"\s+", " ", t).strip()


async def _request(b: Backend, text: str, instruction: str | None, ref: tuple[bytes, str] | None, cfg: float, seed: int,
                   speaker: str | None = None, language: str | None = None) -> tuple[bytes, int]:
    data = b.form(text, instruction, cfg, seed, speaker, language)
    files = None
    if ref:
        data["ref_text"] = ref[1]
        files = {"ref_audio": ("ref.wav", ref[0], "audio/wav")}
    async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=10)) as c:
        r = await c.post(b.base() + "/v1/audio/speech", data=data, files=files)
        if r.status_code != 200:
            try:
                msg = r.json().get("detail") or r.text
            except Exception:
                msg = r.text
            raise TTSError(f"{b.title}: {str(msg)[:300]}")
        return r.content, int(r.headers.get("x-sample-rate") or 24000)


def _wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


async def synthesize(text: str, voice: str | None = None, instruction: str | None = None,
                     cfg: float | None = None, seed: int | None = None, on_progress=None,
                     model: str | None = None, language: str | None = None) -> tuple[bytes, dict]:
    """Speak `text`; returns (wav bytes, info). `instruction` directs delivery (or designs a voice).
    `model` picks Breeze TTS 2 or Qwen3-TTS (default: the one in Settings); a Qwen built-in voice,
    or one cloned without its words, always speaks with Qwen3-TTS."""
    parts = split_text(text)
    if not parts:
        raise TTSError("There's nothing to say.")
    v = get_voice(voice) or (None if instruction else PRESETS[0] | {"kind": "designed"})
    b = BACKENDS["qwen3"] if qwen_only(v) else backend(model)
    if not b.installed():
        raise TTSError(f"{b.title} isn't installed.")
    ref, speaker, note = None, None, None
    design = (instruction or "").strip() or None
    if v and v.get("kind") == "cloned":
        if isinstance(b, Qwen3) and "clone" not in b.kinds():
            raise TTSError("Qwen3-TTS clones voices with its Base model, which isn't downloaded.")
        d = _voice_path(v["id"])
        ref = ((d / "ref.wav").read_bytes(), v["ref_text"])
        design = design or (v.get("instruction") or None)
        if design and not b.directs_clones:
            note, design = f"{b.title} can't direct a cloned voice, so the delivery instruction was left out.", None
    elif v and v.get("kind") == "speaker":
        speaker = v["speaker"]  # `instruction`, if any, directs how it speaks
    elif v and not design:
        design = v["instruction"]
    if isinstance(b, Qwen3) and not speaker and not ref and "design" not in b.kinds():
        raise TTSError("Qwen3-TTS designs voices with its VoiceDesign model, which isn't downloaded; pick one of its built-in voices.")
    if cfg is None:
        cfg = 4.0 if design else 1.0  # Breeze: CFG 4 makes it follow a description or direction
    seed = int(seed if seed is not None else 42)
    # a designed voice is only described: keep later passages in the same voice by cloning the first
    keep_voice = not ref and not speaker and (not isinstance(b, Qwen3) or "clone" in b.kinds())
    async with _lock:
        await _free_gpu(b)
        await b.ensure()
        if _idle_task and not _idle_task.done():
            _idle_task.cancel()
        t0 = time.time()
        pcm, rate = b"", 24000
        segments = []  # (start s, end s, text) of each passage, so a clip can become a voice later
        first: tuple[bytes, str] | None = None
        for i, part in enumerate(parts):
            if on_progress:
                on_progress(i / len(parts), f"Speaking {i + 1}/{len(parts)}")
            use_ref = ref or (first if keep_voice else None)
            # Qwen's cloning model takes no instruction; Breeze keeps following it
            ins = design if not (use_ref and not b.directs_clones) else None
            chunk, rate = await _request(b, part, ins, use_ref, cfg, seed, speaker, language)
            if first is None and keep_voice:
                first = (_wav(chunk, rate), part)
            start = len(pcm) / 2 / rate
            pcm += chunk
            segments.append((round(start, 3), round(len(pcm) / 2 / rate, 3), part))
            pcm += b"\x00\x00" * int(rate * 0.25)  # a short breath between passages
        _schedule_idle_stop()
    seconds = len(pcm) / 2 / rate
    info = {"voice": (v or {}).get("name") or "Custom", "voice_id": (v or {}).get("id"), "instruction": instruction or None,
            "model": b.id, "cfg": cfg if b.cfg else None, "seed": seed,
            "language": (language or "Auto") if isinstance(b, Qwen3) else None, "note": note,
            "seconds": round(seconds, 1), "took": round(time.time() - t0, 1), "parts": len(parts), "segments": segments}
    return _wav(pcm, rate), info


async def speak_to_gallery(text: str, voice: str | None = None, instruction: str | None = None,
                           cfg: float | None = None, seed: int | None = None, source: str = "studio",
                           model: str | None = None, language: str | None = None) -> dict:
    wav, info = await synthesize(text, voice, instruction, cfg, seed, model=model, language=language)
    b = BACKENDS[info["model"]]
    gid = "g_" + uuid.uuid4().hex[:10]
    (config.GALLERY_DIR / f"{gid}.wav").write_bytes(wav)
    meta = {"id": gid, "file": f"{gid}.wav", "kind": "audio", "template": f"tts_{b.id}", "model": b.title,
            "prompt": text, "params": {k: v for k, v in info.items() if v is not None and k not in ("voice_id", "took", "parts", "segments", "note")},
            "created": time.time(), "source": source, "duration": info["seconds"], "segments": info["segments"]}
    (config.GALLERY_DIR / f"{gid}.json").write_text(json.dumps(meta))
    return {**meta, "took": info["took"], "note": info["note"]}
