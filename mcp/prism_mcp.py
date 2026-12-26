#!/usr/bin/env python3
"""Prism as an MCP server: lets Claude Code (or any MCP client) use the models on this computer.

Tools: make and edit images, make videos (also endless ones), edit videos, make, refine and export
3D models, speech, sound and music, upscaling and background removal, the computer (a local model using the
desktop with the mouse and keyboard), and local agents: Prism chats
that work on a task by themselves with the local language model (subagents that run on your GPU).

It talks to Prism's own API (Prism must be running). Register it with Claude Code:

    claude mcp add --scope user prism -- /path/to/Prism/.venv/bin/python /path/to/Prism/mcp/prism_mcp.py

Speaks MCP over stdio (JSON-RPC, one message per line). No dependencies beyond Prism's own venv.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from prism import config  # noqa: E402  (paths of the gallery and uploads)

BASE = os.environ.get("PRISM_URL", "http://127.0.0.1:8420").rstrip("/")
VERSION = "1.0"
_out_lock = threading.Lock()


class ToolError(Exception):
    pass


# ------------------------------------------------------------------ Prism API

def api() -> httpx.Client:
    return httpx.Client(base_url=BASE, timeout=httpx.Timeout(120, connect=5), headers={"Origin": BASE})


def get(path: str, **params):
    try:
        with api() as c:
            r = c.get(path, params=params or None)
    except httpx.ConnectError:
        raise ToolError(f"Prism isn't running (nothing answers at {BASE}). Start it with launch-prism.sh, then try again.")
    if r.status_code >= 400:
        raise ToolError(_err(r))
    return r.json()


def post(path: str, body: dict | None = None, timeout: float = 120):
    try:
        with api() as c:
            r = c.post(path, json=body or {}, timeout=timeout)
    except httpx.ConnectError:
        raise ToolError(f"Prism isn't running (nothing answers at {BASE}). Start it with launch-prism.sh, then try again.")
    if r.status_code >= 400:
        raise ToolError(_err(r))
    return r.json()


def _err(r) -> str:
    try:
        return str(r.json().get("detail") or r.text)[:600]
    except Exception:
        return r.text[:600] or f"HTTP {r.status_code}"


def upload(ref: str) -> str:
    """A picture, video or sound for Prism: a gallery id (g_…) as it is, a file path uploaded."""
    ref = (ref or "").strip()
    if not ref:
        raise ToolError("empty file reference")
    if ref.startswith(("g_", "att_")) and "/" not in ref:
        return ref.split(".")[0]
    p = Path(ref).expanduser()
    if not p.is_file():
        raise ToolError(f"No such file: {ref}")
    with api() as c, open(p, "rb") as fh:
        r = c.post("/api/uploads", files={"files": (p.name, fh, "application/octet-stream")})
    if r.status_code >= 400:
        raise ToolError(_err(r))
    return r.json()["files"][0]["id"]


def catalog() -> list[dict]:
    return get("/api/media/catalog")["templates"]


def settings() -> dict:
    return get("/api/settings")


def pick(task: str | tuple, model: str | None = None, prefer: tuple = (), need_one_image: bool = False) -> dict:
    """The model to use: the one asked for (id or part of its name), else Prism's choice for the job."""
    tasks = (task,) if isinstance(task, str) else task
    ready = [t for t in catalog() if t["ready"] and t["task"] in tasks]
    if need_one_image:
        ready = [t for t in ready if (t.get("image_count") or 1) <= 1] or ready
    if not ready:
        raise ToolError(f"No model for this is installed in Prism ({'/'.join(tasks)}). Install one from Prism's Models page "
                        f"({BASE}/#/models/media), or ask prism_status what's ready.")
    if model:
        m = model.lower()
        hit = next((t for t in ready if t["id"].lower() == m), None) or next(
            (t for t in ready if m in (t["id"] + " " + t["title"] + " " + (t.get("family") or "")).lower()), None)
        if not hit:
            raise ToolError(f"'{model}' isn't an installed model for this. Installed: " + "; ".join(f"{t['id']} ({t['title']})" for t in ready))
        return hit
    for want in prefer:
        hit = next((t for t in ready if t["id"] == want), None)
        if hit:
            return hit
    return sorted(ready, key=lambda t: (t.get("rank", 99), t["title"]))[0]


ASPECTS = {"1:1": (1, 1), "4:5": (4, 5), "3:4": (3, 4), "2:3": (2, 3), "9:16": (9, 16), "16:9": (16, 9), "3:2": (3, 2), "4:3": (4, 3), "21:9": (21, 9)}


def dims(entry: dict, aspect: str | None, width: int | None, height: int | None, short: int | None = None) -> tuple[int | None, int | None]:
    if width and height:
        return int(width) // 16 * 16, int(height) // 16 * 16
    if not aspect and not short:
        return None, None
    a, b = ASPECTS.get((aspect or "1:1").replace("x", ":"), (1, 1))
    base = short or (720 if entry.get("kind") == "video" else 1024)
    if a >= b:
        h = base
        w = round(base * a / b / 16) * 16
    else:
        w = base
        h = round(base * b / a / 16) * 16
    return w, h


# ------------------------------------------------------------------ jobs and results

class Progress:
    """MCP progress notifications, when the client asked for them (keeps long calls alive)."""

    def __init__(self, token):
        self.token = token
        self.last = 0.0

    def __call__(self, frac: float, message: str = ""):
        if self.token is None or time.time() - self.last < 2:
            return
        self.last = time.time()
        send({"jsonrpc": "2.0", "method": "notifications/progress",
              "params": {"progressToken": self.token, "progress": round(max(0.0, min(1.0, frac)) * 100, 1), "total": 100, "message": message}})


def wait_job(job_id: str, timeout: float, progress: Progress) -> dict:
    t0 = time.time()
    while True:
        j = next((x for x in get("/api/generate/jobs")["jobs"] if x["id"] == job_id), None)
        if not j:
            raise ToolError(f"Prism doesn't know job {job_id} (it may have restarted).")
        if j["status"] in ("done", "error", "cancelled"):
            return j
        progress(j.get("progress") or 0, j.get("stage") or "")
        if time.time() - t0 > timeout:
            return j
        time.sleep(2)


def run_job(body: dict, timeout: float, progress: Progress, wait: bool = True) -> list[dict]:
    r = post("/api/generate", body)
    jobs = r["jobs"]
    if not wait:
        return [{"type": "text", "text": "Started in Prism: " + ", ".join(j["id"] for j in jobs) + ". Use check_job to see how it's going and get the result."}]
    out = []
    for j in jobs:
        out.extend(job_content(wait_job(j["id"], timeout, progress), body.get("save_to")))
    return out


def gallery_path(meta: dict) -> Path:
    return config.GALLERY_DIR / meta["file"]


def save_copy(src: Path, save_to: str | None, n: int = 0) -> Path | None:
    if not save_to:
        return None
    dest = Path(save_to).expanduser()
    if save_to.endswith(("/", os.sep)) or dest.is_dir():
        dest.mkdir(parents=True, exist_ok=True)
        dest = dest / src.name
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if n:
            dest = dest.with_name(f"{dest.stem}_{n + 1}{dest.suffix}")
    shutil.copy2(src, dest)
    return dest


def look(meta: dict) -> dict | None:
    """A small picture of the result for the model to see: the image itself, or frames from a video."""
    try:
        if meta["kind"] == "image":
            with api() as c:
                r = c.get(f"/media/thumb/{meta['file']}", params={"w": 768})
            if r.status_code == 200:
                return {"type": "image", "data": base64.b64encode(r.content).decode(), "mimeType": r.headers.get("content-type", "image/webp")}
        elif meta["kind"] == "video":
            from prism.videotools import _cmd
            with tempfile.TemporaryDirectory() as td:
                out = Path(td) / "strip.jpg"
                dur = float(meta.get("duration") or 5)
                ts = [dur * f for f in (0.1, 0.5, 0.9)]
                # three frames side by side: start, middle, end
                args = ["-y", "-v", "error"]
                for t in ts:
                    args += ["-ss", f"{t:.2f}", "-i", str(gallery_path(meta))]
                args += ["-filter_complex", "[0:v]scale=320:-2[a];[1:v]scale=320:-2[b];[2:v]scale=320:-2[c];[a][b][c]hstack=3",
                         "-frames:v", "1", "-q:v", "4", str(out)]
                subprocess.run(_cmd("ffmpeg", args), capture_output=True, timeout=60)
                if out.exists():
                    return {"type": "image", "data": base64.b64encode(out.read_bytes()).decode(), "mimeType": "image/jpeg"}
    except Exception:
        pass
    return None


def job_content(j: dict, save_to: str | None = None) -> list[dict]:
    if j["status"] == "error":
        raise ToolError(f"{j['title']} failed: {j.get('error') or 'unknown error'}")
    if j["status"] == "cancelled" and not j.get("results"):
        raise ToolError(f"{j['title']} was cancelled.")
    if j["status"] not in ("done", "cancelled"):
        return [{"type": "text", "text": f"Still working ({j['stage']}, {round((j.get('progress') or 0) * 100)}%). Job id {j['id']}: "
                 "call check_job with it to wait for the result."}]
    out = []
    for i, m in enumerate(j.get("results") or []):
        p = gallery_path(m)
        copy = save_copy(p, save_to, i)
        info = {"gallery_id": m["id"], "kind": m["kind"], "file": str(copy or p), "model": m.get("model")}
        if copy:
            info["gallery_file"] = str(p)
        for k in ("width", "height", "duration", "clips", "story"):
            if m.get(k):
                info[k] = m[k]
        out.append({"type": "text", "text": json.dumps(info, ensure_ascii=False)})
        seen = look(m)
        if seen:
            out.append(seen)
    return out or [{"type": "text", "text": "It finished but made nothing."}]


# ------------------------------------------------------------------ tools

def t_status(a, progress):
    st = get("/api/status")
    cat = [t for t in catalog() if t["ready"]]
    jobs = {"image": "t2i", "edit image": "edit", "video": ("t2v", "i2v"), "edit video": "vedit", "3D": "i23d", "refine 3D": "refine3d",
            "sound": "sound", "music": "music", "upscale": "upscale", "remove background": "background"}
    lines = [f"Prism at {BASE}: language models {'up' if st['ollama']['up'] else 'down'}, ComfyUI {'up' if st['comfy']['up'] else 'starts when needed'}."]
    prefs = settings()
    defaults = {"image": prefs.get("default_image_model"), "video": prefs.get("default_video_model")}
    for job, task in jobs.items():
        tasks = (task,) if isinstance(task, str) else task
        found = [t for t in cat if t["task"] in tasks]
        found.sort(key=lambda t: t["id"] != defaults.get(job))  # the default first
        names = [f"{t['title']} [{t['id']}]" + (" (default)" if t["id"] == defaults.get(job) else "") for t in found]
        more = f" and {len(names) - 8} more" if len(names) > 8 else ""
        lines.append(f"- {job}: " + ("; ".join(names[:8]) + more if names else "nothing installed"))
    try:
        tts = get("/api/tts")
        lines.append("- speech: " + ", ".join(m.get("model") or m["id"] for m in tts.get("models", []) if m.get("installed")))
    except ToolError:
        pass
    try:
        lines.append("- chat models (for local agents): " + ", ".join(m["name"] for m in get("/api/llm/models")["models"]))
    except ToolError:
        pass
    busy = [j for j in get("/api/generate/jobs")["jobs"] if j["status"] in ("running", "queued")]
    if busy:
        lines.append("Working on: " + "; ".join(f"{j['title']} ({j['stage']})" for j in busy))
    return [{"type": "text", "text": "\n".join(lines)}]


def t_generate_image(a, progress):
    e = pick("t2i", a.get("model"), prefer=(settings().get("default_image_model") or "",))
    w, h = dims(e, a.get("aspect"), a.get("width"), a.get("height"))
    return run_job({"template": e["id"], "prompt": a["prompt"], "negative_prompt": a.get("avoid"), "width": w, "height": h,
                    "seed": a.get("seed"), "count": a.get("count") or 1, "steps": a.get("steps"), "save_to": a.get("save_to")},
                   a.get("timeout") or 900, progress)


def t_edit_image(a, progress):
    e = pick("edit", a.get("model"))
    imgs = [upload(a["image"])] + [upload(x) for x in a.get("more_images") or []]
    return run_job({"template": e["id"], "prompt": a["instruction"], "images": imgs, "seed": a.get("seed"), "count": a.get("count") or 1,
                    "save_to": a.get("save_to")}, a.get("timeout") or 900, progress)


def t_enhance_image(a, progress):
    task = {"upscale": "upscale", "remove_background": "background"}[a.get("task") or "upscale"]
    e = pick(task, a.get("model"))
    return run_job({"template": e["id"], "prompt": "", "images": [upload(a["image"])], "scale": a.get("scale"), "save_to": a.get("save_to")}, a.get("timeout") or 900, progress)


def t_generate_video(a, progress):
    imgs = [upload(x) for x in [a.get("start_image"), a.get("end_image")] if x]
    if a.get("end_image") and not a.get("start_image"):
        raise ToolError("An end frame needs a start frame too.")
    if a.get("end_image"):
        ready = [t for t in catalog() if t["ready"] and t["task"] == "i2v" and (t.get("image_count") or 1) >= 2]
        if not ready:
            raise ToolError("No first-and-last-frame video model is installed.")
        e = pick("i2v", a.get("model") or ready[0]["id"])
    elif imgs:
        e = pick("i2v", a.get("model"), prefer=("video_minimax_h3_i2v",), need_one_image=True)
    else:
        e = pick("t2v", a.get("model"), prefer=(settings().get("default_video_model") or "",))
    w, h = dims(e, a.get("aspect") or "16:9", a.get("width"), a.get("height"), short={"480p": 480, "720p": 720, "1080p": 1080}.get(a.get("resolution") or "720p"))
    return run_job({"template": e["id"], "prompt": a["prompt"], "images": imgs, "seconds": a.get("seconds") or 5, "width": w, "height": h,
                    "turbo": a.get("turbo"), "seed": a.get("seed"), "save_to": a.get("save_to")},
                   a.get("timeout") or 3600, progress, a.get("wait", True))


def t_endless_video(a, progress):
    story = a["story"] if isinstance(a["story"], list) else [x for x in str(a["story"]).splitlines() if x.strip()]
    e = pick("i2v", a.get("model"), prefer=("video_minimax_h3_i2v",), need_one_image=True)
    w, h = dims(e, a.get("aspect") or "16:9", None, None, short={"480p": 480, "720p": 720, "1080p": 1080}.get(a.get("resolution") or "720p"))
    imgs = [upload(a["start_image"])] if a.get("start_image") else []
    return run_job({"template": e["id"], "prompt": "\n".join(story), "images": imgs, "seconds": a.get("seconds_per_clip") or 5, "width": w,
                    "height": h, "turbo": a.get("turbo"), "seed": a.get("seed"), "save_to": a.get("save_to"),
                    "endless": {"clips": int(a.get("clips") or len(story)), "keep_going": bool(a.get("keep_going", True))}},
                   a.get("timeout") or 7200, progress, a.get("wait", True))


def t_edit_video(a, progress):
    e = pick("vedit", a.get("model"))
    return run_job({"template": e["id"], "prompt": a["instruction"], "videos": [upload(a["video"])], "seconds": a.get("seconds"),
                    "seed": a.get("seed"), "save_to": a.get("save_to")}, a.get("timeout") or 3600, progress, a.get("wait", True))


def t_make_3d(a, progress):
    e = pick("i23d", a.get("model"), prefer=("3d_trellis2_image_to_model",))
    imgs = [upload(a["image"])] + [upload(x) for x in a.get("more_views") or []]
    body = {"template": e["id"], "prompt": a.get("prompt") or "", "images": imgs, "seed": a.get("seed")}
    for k in ("detail", "faces", "texture_size"):
        if a.get(k):
            body[k] = a[k]
    out = run_job({**body, "save_to": None if a.get("export_format") else a.get("save_to")}, a.get("timeout") or 1800, progress)
    if a.get("export_format") and a["export_format"] != "glb":
        gid = json.loads(out[0]["text"])["gallery_id"]
        out += t_export_3d({"model": gid, "format": a["export_format"], "save_to": a.get("save_to")}, progress)
    return out


def t_refine_3d(a, progress):
    e = pick("refine3d", None)
    body = {"template": e["id"], "model3d": a["model"], "images": [upload(a["image"])] if a.get("image") else [],
            "resolution": a.get("resolution") or 1024, "remove_background": a.get("remove_background", True), "save_to": a.get("save_to")}
    return run_job(body, a.get("timeout") or 3600, progress)


def t_export_3d(a, progress):
    gid, fmt = Path(str(a["model"])).stem.split(".")[0], (a.get("format") or "glb").lower()
    if not gid.startswith("g_"):
        raise ToolError("Give the 3D model's gallery id (g_…): list_gallery kind=3d lists them.")
    with api() as c:
        r = c.get(f"/api/gallery/{gid}/export", params={"format": fmt}, timeout=600)
    if r.status_code >= 400:
        raise ToolError(_err(r))
    name = f"{gid}.{'zip' if fmt == 'obj' else fmt}"
    dest = Path(a["save_to"]).expanduser() if a.get("save_to") else config.CACHE_DIR / "exports" / name
    if a.get("save_to") and (a["save_to"].endswith(("/", os.sep)) or dest.is_dir()):
        dest = dest / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(r.content)
    note = " (a zip with the .obj, its .mtl and the texture)" if fmt == "obj" else ""
    return [{"type": "text", "text": json.dumps({"file": str(dest), "format": fmt, "bytes": len(r.content)}) + note}]


def t_speech(a, progress):
    body = {"text": a["text"], "voice": a.get("voice"), "model": a.get("model"), "language": a.get("language"),
            "instruction": a.get("instruction"), "mood": a.get("mood"), "pace": a.get("pace"), "seed": a.get("seed")}
    m = post("/api/tts/speak", {k: v for k, v in body.items() if v is not None}, timeout=a.get("timeout") or 1200)
    p = gallery_path(m)
    copy = save_copy(p, a.get("save_to"))
    info = {"gallery_id": m["id"], "file": str(copy or p), "seconds": m.get("duration"), "model": m.get("model"), "voice": (m.get("params") or {}).get("voice")}
    if m.get("note"):
        info["note"] = m["note"]
    return [{"type": "text", "text": json.dumps(info, ensure_ascii=False)}]


def t_voices(a, progress):
    tts = get("/api/tts")
    vs = tts.get("voices") or []
    model = (a.get("model") or "").lower()
    rows = [v for v in vs if not model or model in json.dumps(v.get("models", v.get("model", ""))).lower()]
    return [{"type": "text", "text": "\n".join(f"{v['id']}: {v.get('name', '')} {('(' + v['language'] + ')') if v.get('language') else ''} "
                                               f"[{', '.join(v.get('models') or [])}]" for v in rows[:120]) or "No voices."}]


def t_sound(a, progress):
    music = (a.get("kind") or "sfx") == "music" or bool(a.get("lyrics"))
    e = pick("music" if music else "sound", a.get("model"))
    body = {"template": e["id"], "prompt": a["prompt"], "seconds": a.get("seconds") or (150 if a.get("lyrics") else 30 if music else 5), "seed": a.get("seed"),
            "lyrics": a.get("lyrics"),
            "save_to": a.get("save_to")}
    if e.get("params", {}).get("category"):
        body["category"] = "Music" if music else "SFX"
    return run_job(body, a.get("timeout") or 1200, progress)


def t_check_job(a, progress):
    j = wait_job(a["job_id"], a.get("wait_seconds") or 600, progress)
    return job_content(j, a.get("save_to"))


def t_gallery(a, progress):
    items = get("/api/gallery", **({"kind": a["kind"]} if a.get("kind") else {}))["items"][: int(a.get("limit") or 20)]
    return [{"type": "text", "text": "\n".join(json.dumps({"gallery_id": m["id"], "kind": m["kind"], "file": str(gallery_path(m)),
                                                         "prompt": (m.get("prompt") or "")[:160], "model": m.get("model"),
                                                         "made": time.strftime("%Y-%m-%d %H:%M", time.localtime(m.get("created", 0)))}, ensure_ascii=False)
                                              for m in items) or "The gallery is empty."}]


# --- local agents: Prism chats that work by themselves on the local model

def _agent_report(cid: str, full: bool = False) -> str:
    c = get(f"/api/chats/{cid}")
    msgs = [m for m in c["messages"] if m["role"] == "assistant"]
    last = msgs[-1] if msgs else {}
    tools = []
    for m in msgs if full else msgs[-1:]:
        for p in m.get("parts", []):
            if p.get("type") == "tool":
                arg = p.get("args") or {}
                what = arg.get("path") or arg.get("command") or arg.get("url") or arg.get("query") or ""
                tools.append(f"{p['name']}{' ' + str(what)[:100] if what else ''}{' (failed)' if p.get('status') == 'error' else ''}")
    text = "".join(p.get("text", "") for p in last.get("parts", []) if p.get("type") == "text").strip()
    state = "working" if c.get("active_run") else "finished"
    out = {"agent_id": cid, "state": state, "open_in_prism": f"{BASE}/#/{c.get('mode', 'chat')}/{cid}"}
    if c.get("goal"):
        out["goal"] = {k: c["goal"].get(k) for k in ("text", "status", "summary", "evidence") if c["goal"].get(k)}
    if c.get("settings", {}).get("workspace"):
        out["folder"] = c["settings"]["workspace"]
    if last.get("error"):
        out["error"] = last["error"]
    return json.dumps(out, ensure_ascii=False) + (f"\nSteps it took: {'; '.join(tools[-40:])}" if tools else "") + \
        (f"\n\nIts reply:\n{text}" if text else "")


def _agent_wait(cid: str, timeout: float, progress: Progress):
    t0 = time.time()
    while time.time() - t0 < timeout:
        c = get(f"/api/chats/{cid}")
        if not c.get("active_run"):
            return
        n = sum(1 for m in c["messages"] for p in m.get("parts", []) if p.get("type") == "tool")
        progress(min(0.95, (time.time() - t0) / max(timeout, 1)), f"{n} steps so far")
        time.sleep(3)


def t_agent(a, progress):
    mode = a.get("mode") or ("code" if a.get("folder") else "chat")
    cs: dict = {}
    if mode == "code":
        if a.get("folder"):
            f = Path(a["folder"]).expanduser().resolve()
            f.mkdir(parents=True, exist_ok=True)
            cs["workspace"] = str(f)
        if a.get("allow_commands"):
            cs["auto_approve"] = True  # its commands run without asking
        else:
            cs["tool_groups"] = {"shell": False}  # it can read, write and check pages, but not run commands
    c = post("/api/chats", {"mode": mode, "model": a.get("model") or "", "title": ("Claude: " + a["task"])[:60], "settings": cs})
    text = ("/goal " if a.get("goal") else "") + a["task"]
    post(f"/api/chats/{c['id']}/send", {"content": text})
    if a.get("wait", True):
        _agent_wait(c["id"], a.get("timeout") or 1800, progress)
    return [{"type": "text", "text": _agent_report(c["id"], full=True)}]


def t_agent_message(a, progress):
    cid = a["agent_id"]
    if a.get("message"):
        post(f"/api/chats/{cid}/send", {"content": a["message"]})
    if a.get("wait", True):
        _agent_wait(cid, a.get("timeout") or 1800, progress)
    return [{"type": "text", "text": _agent_report(cid)}]


def t_agent_stop(a, progress):
    post(f"/api/chats/{a['agent_id']}/stop")
    return [{"type": "text", "text": _agent_report(a["agent_id"])}]


def _screen_image(kind: str) -> dict | None:
    with api() as c:
        r = c.get("/api/computer/frame.jpg", params={"kind": kind, "w": 1280}, timeout=30)
    if r.status_code != 200:
        return None
    return {"type": "image", "data": base64.b64encode(r.content).decode(), "mimeType": "image/jpeg"}


def t_see_screen(a, progress):
    kind = a.get("screen") or "desktop"
    st = get("/api/computer", kind=kind)["screen"]
    if st.get("state") != "live":
        post("/api/computer/connect", {"kind": kind}, timeout=200)  # the first time, the desktop asks the user
    img = _screen_image(kind)
    if not img:
        raise ToolError("Couldn't get a picture of the screen.")
    return [img]


def t_use_computer(a, progress):
    kind = a.get("screen") or "desktop"
    since = get("/api/computer/log")["next"]
    p = post("/api/computer/task", {"text": a["task"], "kind": kind})
    if p.get("state") not in ("starting", "running"):
        raise ToolError("Prism is already using that computer for another task.")
    lines, outcome, t0, timeout = [], None, time.time(), a.get("timeout") or 900
    while time.time() - t0 < timeout:
        time.sleep(1.5)
        r = get("/api/computer/log", since=since)
        since = r["next"]
        for ev in r["events"]:
            if ev["type"] == "action" and ev.get("label"):
                lines.append(f"- {ev['label']}")
            elif ev["type"] == "ask":
                lines.append(f"- waiting for the user in Prism's Computer page: {ev['text']}")
                progress(min(0.95, (time.time() - t0) / timeout), "waiting for the user's OK in Prism")
            elif ev["type"] in ("error", "notice"):
                lines.append(f"- ({ev['text']})")
            elif ev["type"] == "end":
                outcome = ev
        if outcome:
            break
        progress(min(0.95, (time.time() - t0) / timeout), f"step {r['pilot'].get('steps', 0)}")
    if not outcome:
        post("/api/computer/stop")
        raise ToolError(f"It hadn't finished after {timeout} s, so it was stopped. What it did:\n" + "\n".join(lines[-40:]))
    text = f"{outcome['outcome'].capitalize()} after {outcome.get('steps', 0)} steps: {outcome.get('summary') or ''}\nWhat it did:\n" + "\n".join(lines[-60:])
    out = [{"type": "text", "text": text}]
    img = _screen_image(kind)
    if img:
        out.append(img)
    return out


def obj(props: dict, required: list | None = None) -> dict:
    return {"type": "object", "properties": props, **({"required": required} if required else {})}


S = {"type": "string"}
I = {"type": "integer"}
B = {"type": "boolean"}
FILE = {"type": "string", "description": "A file path, or a Prism gallery id (g_…)."}
SAVE = {"type": "string", "description": "Also copy the result here (a file path or a folder). It's always kept in Prism's gallery too."}
MODEL = {"type": "string", "description": "A model id or part of its name (prism_status lists them). Default: Prism's choice."}
WAIT = {"type": "boolean", "description": "Wait for the result (default true). false: return a job id for check_job."}
TIMEOUT = {"type": "integer", "description": "Seconds to wait before returning a job id instead."}
ASPECT = {"type": "string", "enum": list(ASPECTS), "description": "Shape (default 1:1 for pictures, 16:9 for video)."}
RES = {"type": "string", "enum": ["480p", "720p", "1080p"]}

TOOLS = [
    ("prism_status", "What Prism can do right now: the installed models for each job (images, video, 3D, speech, sound, local agents) and what it's busy with.",
     obj({}), t_status),
    ("generate_image", "Make pictures from a description with a local image model. Returns the file and shows you the picture.",
     obj({"prompt": S, "aspect": ASPECT, "width": I, "height": I, "count": {**I, "description": "How many (1-8), each with its own seed."},
          "avoid": {**S, "description": "What to keep out (negative prompt)."}, "seed": I, "steps": I, "model": MODEL, "save_to": SAVE, "timeout": TIMEOUT},
         ["prompt"]), t_generate_image),
    ("edit_image", "Change a picture by describing the change (\"make it night\", \"remove the car\", \"put this logo on the mug\").",
     obj({"image": FILE, "instruction": S, "more_images": {"type": "array", "items": S, "description": "Reference pictures, for models that take them."},
          "count": I, "seed": I, "model": MODEL, "save_to": SAVE, "timeout": TIMEOUT}, ["image", "instruction"]), t_edit_image),
    ("enhance_image", "Upscale a picture, or cut out its background (transparent PNG).",
     obj({"image": FILE, "task": {"type": "string", "enum": ["upscale", "remove_background"]},
          "scale": {"type": "integer", "enum": [1, 2, 4], "description": "How many times bigger (default 4; 1 only sharpens)."}, "model": MODEL, "save_to": SAVE, "timeout": TIMEOUT},
         ["image"]), t_enhance_image),
    ("generate_video", "Make a video (most models add sound) from a description, optionally starting from a picture, or between a first and last frame. "
     "Takes one to several minutes; you see frames from it.",
     obj({"prompt": S, "start_image": FILE, "end_image": FILE, "seconds": {"type": "number", "description": "Length (default 5)."},
          "aspect": ASPECT, "resolution": RES, "width": I, "height": I, "turbo": {**B, "description": "The model's fast mode, if it has one."},
          "seed": I, "model": MODEL, "save_to": SAVE, "wait": WAIT, "timeout": TIMEOUT}, ["prompt"]), t_generate_video),
    ("endless_video", "Make one long continuous video, clip after clip, each starting from the last frame of the one before. "
     "story: one line per clip. With keep_going, the local chat model writes further scenes after the lines run out.",
     obj({"story": {"type": "array", "items": S}, "clips": {**I, "description": "How many clips in all (default: one per story line)."},
          "seconds_per_clip": {"type": "number"}, "keep_going": B, "start_image": FILE, "aspect": ASPECT, "resolution": RES, "turbo": B,
          "seed": I, "model": MODEL, "save_to": SAVE, "wait": WAIT, "timeout": TIMEOUT}, ["story"]), t_endless_video),
    ("edit_video", "Change a video by describing the change (weather, time of day, colours, clothes). Needs a video edit model (Capybara) in Prism.",
     obj({"video": FILE, "instruction": S, "seconds": {"type": "number"}, "seed": I, "model": MODEL, "save_to": SAVE, "wait": WAIT, "timeout": TIMEOUT},
         ["video", "instruction"]), t_edit_video),
    ("make_3d_model", "Turn a picture of an object into a textured 3D model (GLB), optionally exported as OBJ, STL, PLY or OFF.",
     obj({"image": FILE, "more_views": {"type": "array", "items": S, "description": "Other views, for multi-view models."},
          "detail": {**I, "description": "Shape resolution (TRELLIS.2: 1024-2048; Hunyuan3D: 256-512)."}, "faces": {**I, "description": "Max faces."},
          "texture_size": {**I, "description": "1024, 2048 or 4096."}, "export_format": {"type": "string", "enum": ["glb", "obj", "stl", "ply", "off"]},
          "seed": I, "model": MODEL, "save_to": SAVE, "timeout": TIMEOUT}, ["image"]), t_make_3d),
    ("refine_3d_model", "Rebuild a 3D model's shape in much finer detail with Hi3D (shape only, no colours). 5+ minutes.",
     obj({"model": {**S, "description": "The 3D model's gallery id."}, "image": {**FILE, "description": "Its picture (default: the one it was made from)."},
          "resolution": {"type": "integer", "enum": [512, 1024, 1536]}, "remove_background": B, "save_to": SAVE, "timeout": TIMEOUT}, ["model"]), t_refine_3d),
    ("export_3d_model", "Save a 3D model as GLB, OBJ (zip with material and texture), STL, PLY or OFF.",
     obj({"model": {**S, "description": "The 3D model's gallery id (g_…)."}, "format": {"type": "string", "enum": ["glb", "obj", "stl", "ply", "off"]},
          "save_to": SAVE}, ["model", "format"]), t_export_3d),
    ("generate_speech", "Read text aloud with a local voice model. Returns a WAV file.",
     obj({"text": S, "voice": {**S, "description": "A voice id from list_voices."}, "model": {"type": "string", "enum": ["breeze2", "qwen3", "zonos3"]},
          "language": S, "mood": {**S, "description": "ZONOS3: Neutral, Happy, Calm, Sad, Angry, Excited, Scared, Confused, Lively, Whisper, Loud."},
          "pace": {"type": "string", "enum": ["Slower", "Normal", "Faster"]}, "instruction": {**S, "description": "How to say it (Qwen3, Breeze)."},
          "seed": I, "save_to": SAVE, "timeout": TIMEOUT}, ["text"]), t_speech),
    ("list_voices", "The voices generate_speech can use.", obj({"model": S}), t_voices),
    ("generate_sound", "Make a sound effect or music from a description.",
     obj({"prompt": S, "kind": {"type": "string", "enum": ["sfx", "music"]},
          "lyrics": {**S, "description": "Words to sing, for music: lines under [Verse], [Chorus] and so on. Leave out for instrumental."},
          "seconds": {"type": "number", "description": "Length (a song may end sooner)."}, "seed": I, "model": MODEL,
          "save_to": SAVE, "timeout": TIMEOUT}, ["prompt"]), t_sound),
    ("check_job", "Wait for a Prism job started with wait=false (or one that was still running) and get its result.",
     obj({"job_id": S, "wait_seconds": I, "save_to": SAVE}, ["job_id"]), t_check_job),
    ("list_gallery", "Recent things made in Prism, with their files.",
     obj({"kind": {"type": "string", "enum": ["image", "video", "3d", "audio"]}, "limit": I}), t_gallery),
    ("start_local_agent", "Start a local subagent: a Prism chat that works on a task by itself with the local language model on this GPU (no API cost). "
     "In code mode it works in a folder: it reads and writes files and tests web pages in a headless browser, and with allow_commands "
     "it also runs commands and tests. goal=true makes it keep going until it reports the task done. Several can run at once "
     "(wait=false), then use local_agent to follow up.",
     obj({"task": S, "mode": {"type": "string", "enum": ["code", "chat"]}, "folder": {**S, "description": "Project folder for code mode."},
          "goal": B, "allow_commands": {**B, "description": "Let it run shell commands and tests without asking (default false)."},
          "model": {**S, "description": "A local chat model (prism_status lists them)."}, "wait": WAIT, "timeout": TIMEOUT}, ["task"]), t_agent),
    ("local_agent", "Check on a local agent, or send it a follow-up message, and get its latest reply.",
     obj({"agent_id": S, "message": S, "wait": WAIT, "timeout": TIMEOUT}, ["agent_id"]), t_agent_message),
    ("stop_local_agent", "Stop a local agent that's working.", obj({"agent_id": S}, ["agent_id"]), t_agent_stop),
    ("use_computer", "Have Prism's local vision model do a task on this computer's desktop with the mouse and keyboard, step by step, "
     "while the user can watch in Prism's Computer page (or on a pretend practice screen). Anything that sends, buys or deletes for good "
     "waits for the user's OK there; moving the mouse pauses it. Returns what it did and a picture of the screen at the end.",
     obj({"task": {**S, "description": "What to do, in plain words."},
          "screen": {"type": "string", "enum": ["desktop", "practice"], "description": "desktop (default) or the practice screen."},
          "timeout": TIMEOUT}, ["task"]), t_use_computer),
    ("see_screen", "A picture of this computer's screen right now (or of the practice screen). The first time, the desktop asks the user to allow it.",
     obj({"screen": {"type": "string", "enum": ["desktop", "practice"]}}), t_see_screen),
]
BY_NAME = {t[0]: t for t in TOOLS}

# MCP tool annotations: agents (Codex, for one) let read-only tools run without asking each time.
# Nothing here deletes anything, and everything runs on this computer (closed world).
READ_ONLY = {"prism_status", "list_voices", "check_job", "list_gallery", "see_screen"}
TITLES = {"prism_status": "Prism status", "check_job": "Check a Prism job", "list_gallery": "Prism gallery", "list_voices": "Prism voices",
          "use_computer": "Use the computer", "see_screen": "See the screen"}


def annotations(name: str) -> dict:
    a = {"readOnlyHint": name in READ_ONLY, "openWorldHint": False}
    if name not in READ_ONLY:
        a["destructiveHint"] = False
        a["idempotentHint"] = False
    if name in TITLES:
        a["title"] = TITLES[name]
    return a

INSTRUCTIONS = ("Prism runs AI models on this computer's GPU: pictures, picture edits, video (with sound), endless video, video edits, 3D models "
                "with export, speech, sound and music, local language-model agents, and use_computer (a local model using the desktop with the "
                "mouse and keyboard). Call prism_status first to see what's installed. "
                "Results are files in Prism's gallery; pass save_to to also copy them into a project. Long jobs (video, 3D) take minutes: "
                "use wait=false and check_job to do other work meanwhile. One job runs on the GPU at a time; others queue.")


# ------------------------------------------------------------------ MCP over stdio

def send(msg: dict):
    with _out_lock:
        sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def handle(msg: dict):
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion") or "2025-06-18", "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "prism", "version": VERSION}, "instructions": INSTRUCTIONS}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [{"name": n, "description": d, "inputSchema": s, "annotations": annotations(n)} for n, d, s, _ in TOOLS]}
    if method == "tools/call":
        name = params.get("name")
        if name not in BY_NAME:
            raise LookupError(f"unknown tool {name}")
        progress = Progress((params.get("_meta") or {}).get("progressToken"))
        try:
            content = BY_NAME[name][3](params.get("arguments") or {}, progress)
            return {"content": content, "isError": False}
        except ToolError as e:
            return {"content": [{"type": "text", "text": str(e)}], "isError": True}
        except KeyError as e:
            return {"content": [{"type": "text", "text": f"Missing argument: {e}"}], "isError": True}
        except Exception as e:  # noqa: BLE001
            return {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
    if mid is None:  # notifications (initialized, cancelled): nothing to answer
        return None
    raise LookupError(f"method not found: {method}")


def serve(msg: dict):
    try:
        result = handle(msg)
        if msg.get("id") is not None:
            send({"jsonrpc": "2.0", "id": msg["id"], "result": result if result is not None else {}})
    except LookupError as e:
        if msg.get("id") is not None:
            send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": str(e)}})
    except Exception as e:  # noqa: BLE001
        if msg.get("id") is not None:
            send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": str(e)}})


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        if msg.get("method") == "tools/call":  # long jobs run side by side; quick requests answer at once
            threading.Thread(target=serve, args=(msg,), daemon=True).start()
        else:
            serve(msg)


if __name__ == "__main__":
    main()
