"""Run image/video templates on ComfyUI and keep the results in the gallery."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import re
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from . import config, ollama, workflow as W
from .catalog import catalog, file_index
from .comfy import ComfyError, comfy

log = logging.getLogger("prism.generate")

MEDIA_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".mov", ".mkv", ".glb", ".wav", ".mp3", ".flac", ".opus"}
MODEL_EXT = {".glb"}
AUDIO_EXT = {".wav", ".mp3", ".flac", ".opus"}
VIDEO_EXT = {".mp4", ".webm", ".mov", ".mkv", ".gif"}
MAX_SECONDS = 60.0  # longest clip Prism will ask a video model for
MAX_AUDIO_SECONDS = 300.0  # and a sound or music model
UPSCALE_MAX, UPSCALE_TILE = 8192 * 8192, 2048 * 2048  # pixels in the result: the most, and where tiles start
MAX_ENDLESS_CLIPS = 720  # endless video: a safety stop (an hour of 5 s clips)


@dataclass
class GenJob:
    id: str
    template: str
    title: str
    kind: str
    prompt: str
    params: dict
    source: str = "studio"
    status: str = "queued"  # queued | running | done | error | cancelled
    progress: float = 0.0
    stage: str = "Waiting"
    preview: str | None = None
    results: list = field(default_factory=list)
    error: str = ""
    created: float = field(default_factory=time.time)
    finished: float | None = None
    prompt_id: str | None = None
    inputs: list = field(default_factory=list)  # the pictures it was made from (gallery ids or upload urls)

    def public(self, with_preview=True) -> dict:
        d = asdict(self)
        if not with_preview:
            d.pop("preview", None)
        return d


class Generator:
    def __init__(self):
        self.jobs: dict[str, GenJob] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.subs: set[asyncio.Queue] = set()
        self.lock = asyncio.Lock()

    def subscribe(self):
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.subs.add(q)
        return q

    def unsubscribe(self, q):
        self.subs.discard(q)

    def emit(self, job: GenJob):
        msg = job.public()
        for q in list(self.subs):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass

    def list(self):
        return [j.public(with_preview=j.status == "running") for j in sorted(self.jobs.values(), key=lambda j: -j.created)][:50]

    def start(self, template: str, values: dict, images: list[Path] | None = None, source: str = "studio") -> GenJob:
        job = self._new_job(template, values, source, images)
        self.tasks[job.id] = asyncio.create_task(self._run(job, values, images or []))
        return job

    async def run(self, template: str, values: dict, images: list[Path] | None = None, source: str = "chat",
                  on_event: Callable[[GenJob], None] | None = None) -> GenJob:
        job = self._new_job(template, values, source, images)
        task = asyncio.create_task(self._run(job, values, images or [], on_event))
        self.tasks[job.id] = task
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await self.cancel(job.id)
            raise
        return job

    def _new_job(self, template, values, source, images=None) -> GenJob:
        e = catalog.entries.get(template) or {}
        job = GenJob(id=uuid.uuid4().hex[:10], template=template, title=e.get("title", template), kind=e.get("kind", "image"),
                     prompt=values.get("prompt") or "", params={k: v for k, v in values.items() if k not in ("prompt", "videos") and v is not None},
                     source=source, inputs=[_input_ref(Path(p)) for p in [*(images or []), *(values.get("videos") or [])]])
        self.jobs[job.id] = job
        self.emit(job)
        return job

    async def cancel(self, job_id: str):
        job = self.jobs.get(job_id)
        if not job:
            return
        if job.prompt_id:
            await comfy.interrupt(job.prompt_id)
        t = self.tasks.get(job_id)
        if t and not t.done():
            t.cancel()

    async def _run(self, job: GenJob, values: dict, images: list[Path], on_event=None):
        def push():
            self.emit(job)
            if on_event:
                try:
                    on_event(job)
                except Exception:
                    pass

        try:
            async with self.lock:
                from . import sfx, tts
                tts.release_for_other_work()  # speech gives the card back while idle
                if (catalog.entries.get(job.template) or {}).get("engine") != "moss":
                    sfx.release_for_other_work()  # and so does the sound-effect engine
                job.status = "running"
                job.stage = "Preparing"
                push()
                await self._execute(job, values, images, push)
            job.status = "done"
            job.progress = 1.0
            job.stage = "Done"
        except asyncio.CancelledError:
            job.status = "cancelled"
            job.stage = "Cancelled"
        except Exception as e:  # noqa: BLE001
            log.exception("generation failed")
            job.status = "error"
            job.error = str(e) or e.__class__.__name__
            job.stage = "Failed"
        finally:
            job.finished = time.time()
            job.preview = None if job.status == "done" else job.preview
            push()

    async def _execute(self, job: GenJob, values: dict, images: list[Path], push):
        from . import borrow
        if borrow.wanted("media"):  # another of your computers' GPU: the whole job runs there
            return await borrow.run_job(job, values, images, push)
        if values.get("endless"):
            return await self._execute_endless(job, values, images, push)
        engine = (catalog.entries.get(job.template) or {}).get("engine")
        if engine == "moss":
            return await self._execute_moss(job, values, push)
        if engine == "hi3d":
            return await self._execute_hi3d(job, values, images, push)
        if engine == "hunyuan3d":
            return await self._execute_hunyuan3d(job, values, images, push)
        s = config.load()
        from . import cloud
        on_cloud = cloud.wanted("media")
        if s.get("smart_vram") and not (on_cloud and not cloud.wanted("chat")):
            job.stage = "Freeing VRAM"
            push()
            await ollama.unload_all()
        if on_cloud:  # the cloud GPU: start it if it's stopped (minutes), and show what it's doing
            def stage(text):
                job.stage = text
                push()
            stage("Cloud GPU · Connecting")
            try:
                await cloud.ensure("media", stage)
            except cloud.CloudError as e:
                raise ComfyError(str(e)) from None
        job.stage = "Starting ComfyUI"
        push()
        await comfy.ensure()
        oi = await comfy.object_info()
        catalog.build(oi)
        entry = catalog.entries.get(job.template)
        if not entry or not entry.get("supported"):
            raise ComfyError(f"'{job.template}' is not an image/video model Prism can run")
        status = catalog.status(entry, file_index())
        missing = [f["name"] for f in status["files"] if not f["present"]]
        if on_cloud:  # the pod has its own disk: fetch what this model needs onto it
            def got(frac, text):
                job.stage, job.progress = text, 0.0
                push()
            try:
                await cloud.ensure_files(status["files"], got)
            except cloud.CloudError as e:
                raise ComfyError(str(e)) from None
            missing = []
        if missing:
            raise ComfyError(f"{entry['title']} is missing model files: {', '.join(missing)}. Download it from the Models page.")
        flat, _params, wf = catalog.flats[job.template]
        if images and entry.get("needs_image") == "optional":
            enable = {fid for fid in flat.bypassed_images}
            flat = W.convert(wf, oi, enable=enable)
        elif entry.get("needs_image") == "required" and not images:
            raise ComfyError(f"{entry['title']} needs an input image.")
        videos = [Path(p) for p in values.get("videos") or [] if p]
        if entry.get("needs_video") == "required" and not videos:
            raise ComfyError(f"{entry['title']} needs a video to work on.")
        params = W.find_params(flat, oi)

        v = self._values(job, entry, flat, params, values)
        if "scale" in params and images:
            v |= _upscale(images[0], values.get("scale"), "tiling" in params)
        # input images
        if images and "image" in params:
            names = []
            for p in images:
                names.append(await comfy.upload_image(p))
            targets = params["image"].targets
            for i, (fid, inp) in enumerate(targets):
                v.setdefault("_images", {})[(fid, inp)] = names[min(i, len(names) - 1)]
        if videos and "video" in params:  # ComfyUI takes videos through the same upload
            vnames = [await comfy.upload_image(p) for p in videos]
            for i, (fid, inp) in enumerate(params["video"].targets):
                v.setdefault("_images", {})[(fid, inp)] = vnames[min(i, len(vnames) - 1)]
        prompt = W.apply_params(flat.prompt, params, {k: val for k, val in v.items() if not k.startswith("_")})
        for (fid, inp), name in v.get("_images", {}).items():
            prompt[fid]["inputs"][inp] = name
        W.vision_first_frames(prompt)
        for fid, n in prompt.items():
            if n["class_type"].startswith("Save") and "filename_prefix" in n["inputs"]:
                n["inputs"]["filename_prefix"] = f"prism/{job.id}"
        job.params = {k: val for k, val in v.items() if not k.startswith("_") and k != "prompt"}

        # weights for an honest progress bar: samplers dominate
        weights = {}
        for fid, n in prompt.items():
            c = n["class_type"]
            weights[fid] = 30 if ("Sampler" in c or "Sample" in c) else 4 if "Decode" in c or "Encode" in c or "TextGenerate" in c else 1
        total_w = sum(weights.values()) or 1
        done_nodes: set[str] = set()
        current: list = [None, 0.0]

        def recompute():
            w = sum(weights.get(f, 1) for f in done_nodes)
            if current[0] and current[0] not in done_nodes:
                w += weights.get(current[0], 1) * current[1]
            job.progress = min(0.99, w / total_w)

        job.stage = "Queued"
        push()
        pid = await comfy.queue(prompt)
        job.prompt_id = pid
        q = comfy.listen(pid)
        last_preview = 0.0
        try:
            started = time.time()
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), 20)
                except asyncio.TimeoutError:
                    h = await comfy.history(pid)
                    if h.get("status", {}).get("completed") or h.get("outputs"):
                        break
                    if h.get("status", {}).get("status_str") == "error":
                        raise ComfyError(_history_error(h))
                    if time.time() - started > 4 * 3600:
                        raise ComfyError("generation timed out")
                    continue
                t = ev.get("type")
                if t == "execution_cached":
                    done_nodes.update(str(x) for x in ev.get("nodes") or [])
                    recompute()
                elif t == "executing":
                    node = ev.get("node")
                    if current[0]:
                        done_nodes.add(current[0])
                    if node is None:
                        break
                    current[0], current[1] = str(node), 0.0
                    title = (prompt.get(str(node)) or {}).get("_meta", {}).get("title") or (prompt.get(str(node)) or {}).get("class_type", "")
                    job.stage = _friendly(title, prompt.get(str(node), {}).get("class_type", ""))
                    recompute()
                    push()
                elif t == "progress":
                    node = str(ev.get("node") or current[0])
                    mx = ev.get("max") or 1
                    current[0], current[1] = node, (ev.get("value") or 0) / mx
                    base = job.stage.split(" · ")[0]
                    job.stage = f"{base} · {ev.get('value')}/{mx}"
                    recompute()
                    push()
                elif t == "preview":
                    now = time.time()
                    if now - last_preview > 0.3:
                        job.preview = ev["data_url"]
                        last_preview = now
                        push()
                elif t == "execution_error":
                    raise ComfyError(f"{ev.get('node_type', '')}: {ev.get('exception_message', 'failed')}".strip(": "))
                elif t == "execution_interrupted":
                    raise asyncio.CancelledError()
                elif t == "execution_success":
                    break
        finally:
            comfy.unlisten(pid)
        job.stage = "Saving"
        push()
        h = {}
        for _ in range(10):
            h = await comfy.history(pid)
            if h.get("outputs"):
                break
            await asyncio.sleep(0.5)
        job.results = await self._collect(job, h)
        if not job.results:
            raise ComfyError("the workflow finished but saved nothing")

    def _values(self, job: GenJob, entry: dict, flat, params, values: dict) -> dict:
        v: dict = {}
        if values.get("prompt") and "prompt" in params:
            v["prompt"] = values["prompt"]
        # an empty Avoid box keeps the negative prompt the model's makers recommend instead of erasing it
        if "negative_prompt" in params and (values.get("negative_prompt") or "").strip():
            v["negative_prompt"] = _with_negative(params["negative_prompt"].default, values["negative_prompt"].strip())
        is_video = entry.get("kind") == "video"
        snap = 32 if is_video else 16
        if values.get("width") and values.get("height") and "width" in params:
            v["width"] = max(snap * 4, int(round(float(values["width"]) / snap)) * snap)
            v["height"] = max(snap * 4, int(round(float(values["height"]) / snap)) * snap)
        seed = values.get("seed")
        if seed is None or seed == "" or int(seed) < 0:
            seed = random.randint(1, 2**48)
        if "seed" in params:
            v["seed"] = int(seed)
        if values.get("steps") and "steps" in params:
            v["steps"] = max(1, min(200, int(values["steps"])))
        if values.get("cfg") is not None and values.get("cfg") != "" and "cfg" in params:
            v["cfg"] = float(values["cfg"])
        # 3D settings, kept inside each node's own range
        for key, lo, hi in (("detail", 16, 2048), ("faces", 0, 5_000_000), ("texture_size", 256, 8192)):
            if values.get(key) not in (None, "") and key in params:
                v[key] = max(lo, min(hi, int(values[key])))
        if "detail" in v and params["detail"].default is not None:  # TRELLIS.2 takes 1024-2048 in steps of 128, HY 3D 16-512
            d = params["detail"].default
            v["detail"] = max(1024, (v["detail"] // 128) * 128) if d >= 1024 else min(512, v["detail"])
        if values.get("uv_method") in ("pec", "adaptive") and "uv_method" in params:
            v["uv_method"] = values["uv_method"]
        if values.get("turbo") is not None and "turbo" in params:
            v["turbo"] = bool(values["turbo"])  # the template's own fast path (e.g. Wan's Lightning LoRA)
        fps = None
        if "fps" in params:
            fps = values.get("fps") or params["fps"].default
            if values.get("fps"):
                v["fps"] = float(values["fps"])
        if values.get("seconds"):  # what you ask for, within a hard cap (entry["max_seconds"] is only the model's recommended length)
            cap = max(MAX_AUDIO_SECONDS, entry.get("max_seconds") or 0) if entry.get("kind") == "audio" else MAX_SECONDS
            values = {**values, "seconds": max(0.5, min(float(values["seconds"]), cap))}
        if values.get("seconds") and "duration" in params and "length" not in params:
            v["duration"] = float(values["seconds"])  # a template that takes seconds directly (Stable Audio)
        if "lyrics" in params:  # none means instrumental, never the lyrics of the template's own example
            v["lyrics"] = str(values.get("lyrics") or "").strip()
        if values.get("category") and "category" in params:
            v["category"] = str(values["category"])
        if values.get("reprompt") is not None and "reprompt" in params:
            v["reprompt"] = bool(values["reprompt"])
        if values.get("seconds") and "length" in params and fps:
            step = 8 if any("LTX" in n["class_type"] for n in flat.prompt.values()) else 4
            frames = int(round(float(values["seconds"]) * float(fps)))
            frames = max(step + 1, (frames // step) * step + 1)
            v["length"] = frames
        elif values.get("length") and "length" in params:
            v["length"] = int(values["length"])
        return v

    async def _execute_hi3d(self, job: GenJob, values: dict, images: list[Path], push):
        """Hi3D: refine a model from the gallery, guided by a picture (the one it was made from, unless you give one)."""
        from . import hi3d
        ref = values.get("model3d")
        src = gallery_get(str(ref).rsplit("/", 1)[-1].split(".")[0]) if ref else None
        if not src or src.get("kind") != "3d":
            raise ComfyError("Pick the 3D model to refine.")
        mesh = config.GALLERY_DIR / src["file"]
        picture = images[0] if images else next((p for p in (media_path(r) for r in src.get("inputs") or []) if p), None)
        if not picture:
            raise ComfyError("Add a picture of the object: this model doesn't remember the one it was made from.")
        job.inputs = job.inputs or [_input_ref(picture)]
        job.prompt = job.prompt or src.get("prompt") or ""
        progress, seed = await self._own_the_card(job, values, push)
        res = int(values.get("resolution") or 1024)
        res = 512 if res <= 512 else 1536 if res >= 1536 else 1024
        steps = max(5, min(60, int(values.get("steps") or 25)))
        job.params = {**job.params, "seed": seed, "resolution": res, "steps": steps, "refined_from": src["id"]}
        out = config.CACHE_DIR / f"hi3d_{job.id}.glb"
        try:
            info = await hi3d.refine(picture, mesh, out, res, steps, seed, values.get("remove_background", True) is not False, progress)
        except hi3d.Hi3DError as e:
            raise ComfyError(str(e)) from None
        job.stage = "Saving"
        push()
        data = out.read_bytes()
        out.unlink(missing_ok=True)
        extra = {"faces": int(float(info["faces"]))} if info.get("faces") else {}
        job.results = [self._store(job, data, ".glb", untextured=True, **extra)]

    async def _execute_hunyuan3d(self, job: GenJob, values: dict, images: list[Path], push):
        """Hunyuan3D 2.0: a textured model from one picture, in its own process."""
        from . import hunyuan3d, scripts3d
        if not images:
            raise ComfyError("Add a picture of the object first.")
        progress, seed = await self._own_the_card(job, values, push)
        opts = hunyuan3d.settings(values)
        job.params = {**job.params, "seed": seed, **opts}
        out = config.CACHE_DIR / f"hunyuan3d_{job.id}.glb"
        try:
            info = await hunyuan3d.make(images[0], out, job.template == hunyuan3d.TURBO_ID, seed, opts, progress)
            job.stage = "Saving"
            push()
            data = out.read_bytes()
        except scripts3d.ScriptError as e:
            raise ComfyError(str(e)) from None
        finally:
            out.unlink(missing_ok=True)
        extra = {"faces": int(float(info["faces"]))} if info.get("faces") else {}
        job.results = [self._store(job, data, ".glb", **extra)]

    async def _own_the_card(self, job: GenJob, values: dict, push):
        """Clear the graphics card for a model that runs outside ComfyUI; returns its progress callback and seed."""
        job.stage = "Freeing VRAM"
        push()
        await ollama.unload_all()
        try:
            await comfy.free(force=True)
        except Exception:
            pass

        def progress(p, stage):
            job.progress, job.stage = float(p), stage
            push()

        seed = values.get("seed")
        return progress, random.randint(0, 2**31 - 1) if seed in (None, "") or int(seed) < 0 else int(seed) % (2**31)

    async def _execute_moss(self, job: GenJob, values: dict, push):
        """MOSS-SoundEffect: its own server, not a ComfyUI workflow."""
        from . import sfx

        def progress(p, stage):
            job.progress, job.stage = float(p), stage
            push()

        seed = values.get("seed")
        if seed is None or seed == "" or int(seed) < 0:
            seed = random.randint(1, 2**31 - 1)
        v = {**values, "seed": int(seed) % (2**31 - 1)}
        job.params = {**job.params, "seed": v["seed"]}
        try:
            data, info = await sfx.make(v, on_progress=progress)
        except sfx.SfxError as e:
            raise ComfyError(str(e)) from None
        job.stage = "Saving"
        push()
        job.results = [self._store(job, data, ".flac", duration=round(info["seconds"], 1))]

    # ------------------------------------------------------------------ endless video
    def _text_partner(self, tid: str) -> str | None:
        """A text-to-video model to make the first clip when there's no start picture: the same model family if possible."""
        idx = file_index()
        e = catalog.entries.get(tid) or {}
        ready = [x for x in catalog.entries.values() if x.get("task") == "t2v" and catalog.status(x, idx)["ready"]]
        swap = tid.replace("_continuation", "").replace("_i2v", "_t2v")
        return next((x["id"] for x in ready if x["id"] == swap), None) or next(
            (x["id"] for x in ready if x.get("family") and x.get("family") == e.get("family")), None) or (ready[0]["id"] if ready else None)

    async def _next_scene(self, idea: list[str], story: list[str]) -> str:
        """The chat model writes what happens in the next clip, carrying the story on."""
        model = config.get("default_model")
        if not model:
            return story[-1]
        msgs = [{"role": "system", "content": "You write shot descriptions for an AI video model that makes one long, continuous video, one short "
                 "clip at a time. Each clip starts from the last frame of the one before, so keep the same characters, place and look, and move "
                 "the story forward a little. Reply with only the next clip's description: one or two vivid sentences about what happens, the "
                 "camera and any sound. No numbering, labels or quotes."},
                {"role": "user", "content": "What the video is about:\n" + "\n".join(idea) + "\n\nThe clips so far, in order:\n"
                 + "\n".join(f"{i + 1}. {line}" for i, line in list(enumerate(story))[-10:]) + f"\n\nWrite clip {len(story) + 1}."}]
        try:
            text = await ollama.complete(model, msgs, options={"num_ctx": 4096, "temperature": 0.85, "num_predict": 200}, timeout=300)
        except Exception as e:  # noqa: BLE001
            log.warning("endless video: couldn't write the next scene: %s", e)
            return story[-1]
        finally:
            with contextlib.suppress(Exception):
                await ollama.unload(model)  # give the memory back to the video model
        text = re.sub(r"^\s*(clip\s*\d+[:.)-]?|\d+[.)])\s*", "", text.strip(), flags=re.I).strip().strip('"\u201c\u201d').strip()
        return (text.split("\n\n")[0].strip() or story[-1])[:600]

    async def _execute_endless(self, job: GenJob, values: dict, images: list[Path], push):
        """Endless video: clip after clip, each one starting from the last frame of the one before, joined into one
        video in the gallery that grows as it goes. Runs for a set number of clips, or until you stop it."""
        from . import videotools as vt
        opts = values.get("endless") or {}
        lines = [x.strip() for x in (values.get("prompt") or "").splitlines() if x.strip()]
        if not lines:
            raise ComfyError("Describe what happens first: one line per clip.")
        want = max(0, min(int(opts.get("clips") or 0), MAX_ENDLESS_CLIPS))
        keep_going = bool(opts.get("keep_going", True))
        first = job.template if images else self._text_partner(job.template)
        if not first:
            raise ComfyError("Add a start picture: there's no text-to-video model installed to make the first clip.")
        work = config.CACHE_DIR / "endless" / job.id
        work.mkdir(parents=True, exist_ok=True)
        base = {k: v for k, v in values.items() if k not in ("endless", "prompt", "seed")}
        seed = values.get("seed")
        seed = int(seed) if seed not in (None, "", -1) else random.randrange(2**40)
        clips: list[Path] = []
        story: list[str] = []
        meta: dict | None = None
        start = images[0] if images else None
        try:
            while not want or len(clips) < want:
                i = len(clips)
                where = f"Clip {i + 1}" + (f" of {want}" if want else "")
                if i < len(lines):
                    line = lines[i]
                elif keep_going:
                    job.stage = f"{where} · Writing what happens next"
                    push()
                    line = await self._next_scene(lines, story)
                else:
                    line = lines[-1]
                tid = job.template if start else first
                e = catalog.entries.get(tid) or {}
                sub = GenJob(id=f"{job.id}_{i}", template=tid, title=e.get("title", tid), kind="video", prompt=line, params={}, source="endless")

                def sub_push(sub=sub, i=i, where=where):
                    job.stage = f"{where} · {sub.stage}"
                    job.progress = min(0.99, (i + sub.progress) / want) if want else sub.progress
                    job.preview = sub.preview
                    job.prompt_id = sub.prompt_id
                    push()

                await self._execute(sub, {**base, "prompt": line, "seed": seed + i}, [start] if start else [], sub_push)
                if not job.params.get("width") and sub.params.get("width"):
                    job.params = {**job.params, "width": sub.params["width"], "height": sub.params.get("height")}
                vid = next((r for r in sub.results if r.get("kind") == "video"), None)
                if not vid:
                    raise ComfyError(f"clip {i + 1} came back without a video")
                clip = work / f"clip_{i:04d}{Path(vid['file']).suffix}"
                shutil.move(str(config.GALLERY_DIR / vid["file"]), clip)
                for r in sub.results:  # the clips live only inside the joined video
                    gallery_delete(r["id"])
                clips.append(clip)
                story.append(line)
                job.stage = f"{where} · Joining"
                push()
                start = await vt.last_frame(clip, work / f"frame_{i:04d}.png")
                meta = await self._endless_save(job, meta, clips, story, lines)
        except asyncio.CancelledError:
            if not clips:
                raise
            job.stage = f"Stopped after {len(clips)} clip{'s' if len(clips) != 1 else ''}"  # what's made so far is kept
            log.info("endless video stopped after %d clips", len(clips))
        finally:
            shutil.rmtree(work, ignore_errors=True)

    async def _endless_save(self, job: GenJob, meta: dict | None, clips: list[Path], story: list[str], idea: list[str]) -> dict:
        from . import videotools as vt
        gid = meta["id"] if meta else "g_" + uuid.uuid4().hex[:10]
        dest = config.GALLERY_DIR / f"{gid}_{len(clips)}{clips[0].suffix}"  # a new name each time: players don't show a stale copy
        await vt.join(clips, dest)
        if meta and meta["file"] != dest.name:
            (config.GALLERY_DIR / meta["file"]).unlink(missing_ok=True)
        w, h = await vt.size(dest)
        meta = {"id": gid, "file": dest.name, "kind": "video", "template": job.template, "model": job.title,
                "prompt": " ".join(idea) if len(story) <= len(idea) else " ".join(idea) + " …",
                "story": story, "clips": len(clips), "duration": await vt.duration(dest), "endless": True,
                "params": job.params, "created": (meta or {}).get("created") or time.time(), "source": job.source, "job": job.id,
                **({"width": w, "height": h} if w else {}), **({"inputs": job.inputs} if job.inputs else {})}
        (config.GALLERY_DIR / f"{gid}.json").write_text(json.dumps(meta), encoding="utf-8")
        job.results = [meta]
        return meta

    def _store(self, job: GenJob, data: bytes, ext: str, **extra) -> dict:
        """Keep a result that didn't come from ComfyUI in the gallery."""
        gid = "g_" + uuid.uuid4().hex[:10]
        dest = config.GALLERY_DIR / f"{gid}{ext}"
        dest.write_bytes(data)
        kind = "3d" if ext in MODEL_EXT else "audio" if ext in AUDIO_EXT else "video" if ext in VIDEO_EXT else "image"
        meta = {"id": gid, "file": dest.name, "kind": kind, "template": job.template, "model": job.title, "prompt": job.prompt,
                "params": job.params, "created": time.time(), "source": job.source, "job": job.id, **extra}
        if job.inputs:
            meta["inputs"] = job.inputs
        (config.GALLERY_DIR / f"{gid}.json").write_text(json.dumps(meta), encoding="utf-8")
        return meta

    async def _collect(self, job: GenJob, h: dict) -> list[dict]:
        out = []
        cdir = Path(config.get("comfy_dir") or ".")
        for node_out in (h.get("outputs") or {}).values():
            for key, items in node_out.items():
                if not isinstance(items, list):
                    continue
                for it in items:
                    if not isinstance(it, dict) or "filename" not in it:
                        continue
                    if it.get("type") != "output":
                        continue
                    fn, sub = it["filename"], it.get("subfolder", "")
                    ext = Path(fn).suffix.lower()
                    if ext not in MEDIA_EXT:
                        continue
                    gid = "g_" + uuid.uuid4().hex[:10]
                    dest = config.GALLERY_DIR / f"{gid}{ext}"
                    src = cdir / "output" / sub / fn
                    if src.exists():
                        shutil.copy2(src, dest)
                    else:
                        dest.write_bytes(await comfy.view(fn, sub, "output"))
                    kind = "3d" if ext in MODEL_EXT else "audio" if ext in AUDIO_EXT else "video" if ext in VIDEO_EXT else "image"
                    meta = {
                        "id": gid, "file": dest.name, "kind": kind, "template": job.template, "model": job.title,
                        "prompt": job.prompt, "params": job.params, "created": time.time(), "source": job.source,
                        "job": job.id,
                    }
                    if job.inputs:
                        meta["inputs"] = job.inputs
                    w, hgt = _dims(dest)
                    if w:
                        meta["width"], meta["height"] = w, hgt
                    if kind == "audio":
                        secs = _audio_seconds(dest)
                        if secs:
                            meta["duration"] = secs  # the player shows the length before loading the file
                    (config.GALLERY_DIR / f"{gid}.json").write_text(json.dumps(meta), encoding="utf-8")
                    out.append(meta)
        return out


def _with_negative(default, text: str) -> str:
    """What to avoid, in the form the model expects: Fibo's negative prompt is a JSON caption, so the
    words go into its description and the rest of it stays."""
    try:
        cap = json.loads(default)
        if isinstance(cap, dict) and "short_description" in cap:
            return json.dumps({**cap, "short_description": text}, ensure_ascii=False)
    except (TypeError, ValueError):
        pass
    return text


def _upscale(picture: Path, scale, can_tile: bool) -> dict:
    """How many times bigger (1, 2 or 4), less when the result would pass 67 megapixels, and in tiles once it's
    too big to do in one go on a 16 GB card."""
    from PIL import Image
    with Image.open(picture) as im:
        w, h = im.size
    want = float(scale) if str(scale or "") in ("1", "2", "4", "1.0", "2.0", "4.0") else 4.0
    s = next((x for x in (4.0, 2.0) if x <= want and w * h * x * x <= UPSCALE_MAX), 1.0)
    return {"scale": s, **({"tiling": w * h * s * s > UPSCALE_TILE} if can_tile else {})}


def _audio_seconds(p: Path) -> float | None:
    try:
        import soundfile
        return round(soundfile.info(str(p)).duration, 1)
    except Exception:
        pass
    import shutil
    import subprocess
    from . import procs
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)]
    # ffprobe here, or on the host when Prism runs in a container without it
    for args in ([cmd] if shutil.which("ffprobe") else []) + [procs.host_cmd(cmd)]:
        try:
            r = subprocess.run(args, capture_output=True, text=True, timeout=15)
            return round(float(r.stdout.strip().splitlines()[-1]), 1)
        except Exception:
            continue
    return None


def _dims(p: Path) -> tuple[int | None, int | None]:
    try:
        from PIL import Image
        with Image.open(p) as im:
            return im.size
    except Exception:
        return None, None


def _friendly(title: str, class_type: str) -> str:
    c = class_type
    if "Loader" in c or "Load" in c and "Image" not in c:
        return "Loading model"
    if "Sampler" in c or "Sample" in c:
        return "Generating"
    if "Decode" in c:
        return "Decoding"
    if "TextGenerate" in c:
        return "Enhancing prompt"
    if "Encode" in c:
        return "Reading prompt"
    if c.startswith("Save") or c == "CreateVideo":
        return "Saving"
    if "Upscale" in c:
        return "Upscaling"
    return "Preparing"


def _history_error(h: dict) -> str:
    for m in (h.get("status") or {}).get("messages") or []:
        if m and m[0] == "execution_error":
            d = m[1]
            return f"{d.get('node_type', '')}: {d.get('exception_message', '')}"
    return "generation failed"


# ---------------------------------------------------------------- gallery

def gallery_list(limit: int = 500) -> list[dict]:
    items = []
    for p in config.GALLERY_DIR.glob("g_*.json"):
        try:
            items.append(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            pass
    items.sort(key=lambda x: -x.get("created", 0))
    return items[:limit]


def gallery_get(gid: str) -> dict | None:
    p = config.GALLERY_DIR / f"{gid}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def gallery_delete(gid: str) -> bool:
    meta = gallery_get(gid)
    if not meta:
        return False
    (config.GALLERY_DIR / meta["file"]).unlink(missing_ok=True)
    (config.GALLERY_DIR / f"{gid}.json").unlink(missing_ok=True)
    (config.CACHE_DIR / "posters" / f"{gid}.webp").unlink(missing_ok=True)  # a 3D model's still
    return True


def _input_ref(p: Path) -> str:
    """How a result remembers a picture it was made from: its gallery id, or the upload's address."""
    p = Path(p)
    if p.parent.resolve() == config.GALLERY_DIR.resolve():
        return p.stem
    if p.parent.resolve() == config.UPLOADS_DIR.resolve():
        return f"/media/uploads/{p.name}"
    return str(p.name)


def media_path(ref: str) -> Path | None:
    """Resolve a gallery id, upload id or /media/ URL to a local file."""
    ref = (ref or "").strip()
    if not ref:
        return None
    name = ref.rsplit("/", 1)[-1]
    stem = name.split(".")[0]
    if stem.startswith("g_"):
        meta = gallery_get(stem)
        if meta:
            return config.GALLERY_DIR / meta["file"]
    for d in (config.UPLOADS_DIR, config.GALLERY_DIR):
        for p in d.glob(stem + ".*"):
            if p.suffix != ".json":
                return p
    p = Path(ref)
    if p.is_absolute() and p.exists():
        return p
    return None


generator = Generator()
