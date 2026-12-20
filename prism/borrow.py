"""Use another of your computers' GPU over Tailscale (that computer lends it with share.py).

This computer keeps everything that's yours: chats, the gallery, projects, settings. The other one
runs the heavy work:

- chat models: Prism talks to that computer's Ollama, so its models show up here and answer from there;
- pictures, video, 3D, sound and speech: each job is sent there, its pictures and clips go with it,
  and the results are copied back into this gallery and removed there.

The model list, speech voices and readiness all come from that computer, so what you see here is
what it can run.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import time
import uuid
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from . import config

log = logging.getLogger("prism.borrow")

STATE: dict = {"connected": False, "error": "", "host": {}, "checked": 0.0}
CACHE: dict = {"catalog": None, "tts": None}
_task: asyncio.Task | None = None


class BorrowError(Exception):
    pass


# ---------------------------------------------------------------- settings

def parse_code(text: str) -> tuple[str, str]:
    """A connection code as the other computer shows it: https://<machine>.<tailnet>.ts.net:<port>#<key>.
    Also takes the address and key run together as /api/share/<key>, or just an address."""
    text = (text or "").strip()
    key = ""
    if "#" in text:
        text, key = text.split("#", 1)
    m = re.search(r"/api/share/([A-Za-z0-9_-]{16,})", text)
    if m:
        key, text = m.group(1), text[:m.start()]
    if text and "://" not in text:
        text = "https://" + text
    u = urlsplit(text)
    if text and (u.scheme not in ("http", "https") or not u.hostname):
        raise BorrowError("That isn't a computer's address. Copy the connection code from the other computer's Settings.")
    return (f"{u.scheme}://{u.netloc}" if text else ""), key.strip()


def url() -> str:
    return (config.get("borrow_url") or "").rstrip("/")


def key() -> str:
    return (config.get("borrow_key") or "").strip()


def on() -> bool:
    return bool(config.get("borrow_on") and url() and key())


def wanted(kind: str) -> bool:
    """Is this kind of work ("media" or "chat") going to the other computer?"""
    return on() and bool(config.get("borrow_media" if kind == "media" else "borrow_chat"))


def base() -> str:
    return f"{url()}/api/share/{key()}"


def me() -> str:
    return (config.get("borrow_name") or socket.gethostname())[:64]


def host_name() -> str:
    return STATE["host"].get("name") or (urlsplit(url()).hostname or "the other computer").split(".")[0]


def client(timeout: float | None = 60) -> httpx.AsyncClient:
    # Header values must be plain ASCII, and a computer's name may not be (Windows allows any letters)
    return httpx.AsyncClient(base_url=base(), headers={"X-Prism-Borrower": quote(me(), safe=" -_.")},
                             timeout=httpx.Timeout(timeout, connect=10))


def _why(r: httpx.Response) -> str:
    try:
        return r.json().get("detail") or r.text[:200]
    except Exception:
        return r.text[:200] or f"HTTP {r.status_code}"


async def _check(r: httpx.Response) -> httpx.Response:
    if r.status_code >= 400:
        raise BorrowError(f"{host_name()}: {_why(r)}")
    return r


# ---------------------------------------------------------------- routing

def route():
    """Point the chat engine at the other computer and show its models (in memory only)."""
    from .catalog import catalog
    if wanted("chat"):
        config.OVERRIDES["ollama_url"] = base() + "/ollama"
    elif config.OVERRIDES.get("ollama_url", "").startswith(url() or "\0"):
        config.OVERRIDES.pop("ollama_url", None)
    if not url():  # an address that was cleared
        for k in [k for k, v in config.OVERRIDES.items() if "/api/share/" in str(v)]:
            config.OVERRIDES.pop(k, None)
    catalog.remote = {e["id"]: e for e in CACHE["catalog"]} if wanted("media") and CACHE["catalog"] else None


async def refresh() -> dict:
    """Ask the other computer what it has: its models, speech engines and voices."""
    if not on():
        STATE.update(connected=False, error="")
        route()
        return status()
    try:
        async with client(20) as c:
            hello = (await _check(await c.get("/api/share/hello"))).json()
            STATE["host"] = {"name": hello.get("name") or "", "version": hello.get("version") or ""}
            if config.get("borrow_media"):
                CACHE["catalog"] = (await _check(await c.get("/api/media/catalog"))).json()["templates"]
                try:
                    CACHE["tts"] = (await _check(await c.get("/api/tts"))).json()
                except BorrowError:
                    CACHE["tts"] = None
            try:
                g = ((await c.get("/api/system")).json().get("gpu") or {}).get("gpus") or [{}]
                STATE["host"].update(gpu=g[0].get("name", ""), vram_gb=round((g[0].get("vram_total") or 0) / 1024))
            except Exception:
                pass
        STATE.update(connected=True, error="", checked=time.time())
    except (httpx.HTTPError, BorrowError, KeyError, ValueError) as e:
        STATE.update(connected=False, error=_friendly(e), checked=time.time())
    route()
    return status()


def _friendly(e: Exception) -> str:
    if isinstance(e, httpx.ConnectError):
        return f"Can't reach {host_name()}. Is it on, with Prism running and Tailscale connected?"
    if isinstance(e, httpx.TimeoutException):
        return f"{host_name()} didn't answer in time."
    return str(e) or e.__class__.__name__


def status() -> dict:
    return {"on": on(), "url": url(), "has_key": bool(key()), "chat": bool(config.get("borrow_chat")),
            "media": bool(config.get("borrow_media")), "name": me(), **STATE, "host_name": host_name() if url() else ""}


def start_watch():
    """Keep the other computer's model list current while borrowing."""
    global _task

    async def loop():
        while True:
            if on():
                await refresh()
            await asyncio.sleep(60)
    route()
    if _task is None or _task.done():
        _task = asyncio.create_task(loop())


async def find() -> list[dict]:
    """Prism computers on your Tailscale account that answer, and whether they're lending."""
    from . import procs, system
    code, out = await procs.host_run([system.tailscale(), "status", "--json"], timeout=8)
    if code != 0:
        raise BorrowError("Tailscale isn't running on this computer.")
    try:
        st = json.loads(out[out.find("{"):])
    except ValueError:
        raise BorrowError("Couldn't read Tailscale's status.") from None
    me_id = str((st.get("Self") or {}).get("UserID"))
    peers = [p for p in (st.get("Peer") or {}).values()
             if p.get("Online") and str(p.get("UserID")) == me_id and p.get("DNSName") and "tagged-devices" not in str(p.get("Tags"))]
    ports = sorted({int(config.get("remote_port") or 8420), 8420})

    async def probe(p, port):
        addr = f"https://{p['DNSName'].rstrip('.')}:{port}"
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(4, connect=3)) as c:
                r = await c.get(addr + "/api/share/hello")
            if r.status_code == 200 and r.json().get("prism"):
                return {"url": addr, "device": p.get("HostName") or p["DNSName"].split(".")[0], "os": p.get("OS", ""), **r.json()}
        except Exception:
            return None
        return None
    found = await asyncio.gather(*(probe(p, port) for p in peers for port in ports))
    return [f for f in found if f]


async def connect(code_or_url: str, key_: str = "") -> dict:
    u, k = parse_code(code_or_url)
    k = (key_ or k).strip()
    if not u or not k:
        raise BorrowError("Paste the connection code from the other computer (Settings → Lend this GPU).")
    config.save({"borrow_url": u, "borrow_key": k, "borrow_on": True})
    st = await refresh()
    if not st["connected"]:
        config.save({"borrow_on": False})
        route()
        raise BorrowError(st["error"] or "Couldn't connect.")
    return st


def disconnect() -> dict:
    config.save({"borrow_on": False})
    STATE.update(connected=False, error="")
    route()
    return status()


# ---------------------------------------------------------------- jobs

async def _upload(c: httpx.AsyncClient, p: Path) -> str:
    with open(p, "rb") as fh:
        r = await _check(await c.post("/api/uploads", files={"files": (p.name, fh)}))
    return r.json()["files"][0]["id"]


async def _bring_back(c: httpx.AsyncClient, item: dict, **meta) -> dict:
    """Copy one result from the other computer into this gallery, then remove it there."""
    ext = Path(item["file"]).suffix.lower()
    gid = "g_" + uuid.uuid4().hex[:10]
    dest = config.GALLERY_DIR / f"{gid}{ext}"
    part = dest.with_suffix(ext + ".part")
    async with c.stream("GET", f"/media/gallery/{item['file']}", timeout=httpx.Timeout(600, connect=10)) as r:
        await _check(r)
        with open(part, "wb") as fh:
            async for chunk in r.aiter_bytes(1 << 20):
                fh.write(chunk)
    part.replace(dest)
    out = {**{k: v for k, v in item.items() if k not in ("id", "file", "inputs", "job", "took", "note")},
           "id": gid, "file": dest.name, "made_on": host_name(), **meta}
    (config.GALLERY_DIR / f"{gid}.json").write_text(json.dumps(out), encoding="utf-8")
    try:
        await c.delete(f"/api/gallery/{item['id']}")
    except httpx.HTTPError:
        log.warning("couldn't remove %s on %s", item["id"], host_name())
    return out


async def run_job(job, values: dict, images: list[Path], push) -> None:
    """Run a picture/video/3D/sound job on the other computer, mirroring its progress here."""
    from .generate import media_path
    job.stage = f"Sending to {host_name()}"
    push()
    uploaded: list[str] = []
    async with client(120) as c:
        try:
            refs = [await _upload(c, Path(p)) for p in images]
            vids = [await _upload(c, Path(p)) for p in values.get("videos") or [] if p]
            uploaded = refs + vids
            body = {k: v for k, v in values.items() if k != "videos" and v is not None}
            if body.get("model3d"):  # a 3D model from this gallery, to refine there
                mp = media_path(str(body["model3d"]))
                if mp:
                    body["model3d"] = await _upload(c, mp)
                    uploaded.append(body["model3d"])
            r = await _check(await c.post("/api/generate", json={**body, "template": job.template, "images": refs, "videos": vids, "count": 1}))
            hid = r.json()["jobs"][0]["id"]
        except httpx.HTTPError as e:
            await _forget(c, uploaded)
            raise BorrowError(_friendly(e)) from None
        brought: set[str] = set()
        hj: dict = {}
        misses = 0
        try:
            while True:
                await asyncio.sleep(1)
                try:
                    hj = (await _check(await c.get(f"/api/generate/jobs/{hid}"))).json()
                    misses = 0
                except (httpx.HTTPError, BorrowError) as e:
                    misses += 1
                    if misses >= 30:
                        raise BorrowError(f"Lost touch with {host_name()} ({_friendly(e)})") from None
                    job.stage = f"{host_name()} · reconnecting"
                    push()
                    continue
                job.progress = hj.get("progress", job.progress)
                job.stage = f"{host_name()} · {hj.get('stage') or ''}".rstrip(" ·")
                job.preview = hj.get("preview") or job.preview
                for item in hj.get("results") or []:
                    if item["id"] not in brought:
                        brought.add(item["id"])
                        job.results.append(await _bring_back(c, item, job=job.id, source=job.source,
                                                             **({"inputs": job.inputs} if job.inputs else {})))
                push()
                if hj.get("status") in ("done", "error", "cancelled"):
                    break
        except asyncio.CancelledError:
            try:
                await asyncio.shield(c.post(f"/api/generate/{hid}/cancel"))
            except Exception:
                pass
            raise
        finally:
            await _forget(c, uploaded)
    if hj.get("status") == "error":
        raise BorrowError(f"{host_name()}: {hj.get('error') or 'failed'}")
    if hj.get("status") == "cancelled":
        raise BorrowError(f"The job was cancelled on {host_name()}.")


async def _forget(c: httpx.AsyncClient, uploaded: list[str]):
    for aid in uploaded:
        try:
            await c.delete(f"/api/uploads/{aid}")
        except Exception:
            pass


# ---------------------------------------------------------------- speech

async def speak_to_gallery(body: dict) -> dict:
    async with client(900) as c:
        item = (await _check(await c.post("/api/tts/speak", json=body))).json()
        return {**await _bring_back(c, item, source=body.get("source") or "studio"), "took": item.get("took"), "note": item.get("note")}


async def say(body: dict) -> tuple[bytes, dict]:
    async with client(600) as c:
        r = await _check(await c.post("/api/tts/say", json=body))
        return r.content, {"seconds": float(r.headers.get("x-seconds") or 0)}


async def tts_overview() -> dict:
    async with client(20) as c:
        CACHE["tts"] = (await _check(await c.get("/api/tts"))).json()
    return CACHE["tts"]


async def add_voice(name: str, transcript: str, instruction: str, audio: tuple[str, bytes]) -> dict:
    async with client(120) as c:
        r = await _check(await c.post("/api/tts/voices", data={"name": name, "transcript": transcript, "instruction": instruction},
                                      files={"audio": audio}))
    await tts_overview()
    return r.json()


async def delete_voice(vid: str) -> dict:
    async with client(20) as c:
        r = await _check(await c.delete(f"/api/tts/voices/{vid}"))
    await tts_overview()
    return r.json()


async def forward(method: str, path: str, **kw) -> httpx.Response:
    async with client(60) as c:
        return await _check(await c.request(method, path, **kw))
