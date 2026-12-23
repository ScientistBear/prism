"""HTTP API and static UI."""

from __future__ import annotations

import asyncio
import hmac
import io
import json
import logging
import mimetypes
import os
import shutil
import re
import signal
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import agent, chats, config, library, ollama, procs, remote, tts
from .catalog import catalog, file_index, models_root, thumbnail_path
from .comfy import comfy
from .downloads import get_manager
from .generate import gallery_delete, gallery_get, gallery_list, generator, media_path
from .tools import TOOL_GROUPS
from .tools.misc import load_memories, save_memories

log = logging.getLogger("prism.server")

TEXT_EXT = {".txt", ".md", ".py", ".js", ".ts", ".tsx", ".jsx", ".json", ".csv", ".html", ".css", ".yaml", ".yml", ".toml",
            ".xml", ".sh", ".c", ".cpp", ".h", ".hpp", ".rs", ".go", ".java", ".kt", ".rb", ".php", ".sql", ".ini", ".cfg",
            ".log", ".tex", ".lua", ".swift", ".cs", ".vue", ".svelte", ".env", ".gitignore", ".dockerfile"}


async def _warm():
    """Bring the engines up in the background so the first request is quick."""
    try:
        await procs.ensure_ollama()
    except Exception:
        log.exception("ollama warmup")
    try:
        s = config.load()
        from . import borrow
        if s.get("manage_comfy") and s.get("comfy_dir") and not borrow.wanted("media"):
            await comfy.ensure()
            oi = await comfy.object_info(refresh=True)
            catalog.build(oi)
    except Exception as e:  # noqa: BLE001
        log.warning("ComfyUI warmup: %s", e)
        oi = comfy.cached_object_info()
        if oi:
            catalog.build(oi)


async def _after_download(job):
    if job.kind == "files":
        comfy.invalidate()
        try:
            if await procs.comfy_up():
                catalog.build(await comfy.object_info(refresh=True))
        except Exception:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    procs.adopt()
    chats.purge_temporary(older_than=6 * 3600)  # temporary chats a closed tab left behind
    mgr = get_manager()
    mgr.on_done.append(_after_download)
    oi = comfy.cached_object_info()
    if oi:
        try:
            catalog.build(oi)
        except Exception:
            log.exception("catalog build")
    from . import borrow
    borrow.start_watch()  # using another computer's GPU: point chat at it and keep its model list
    warm = asyncio.create_task(_warm())
    from . import cloud
    cloud.start_watch()  # stops the cloud GPU when it's idle
    from . import updater
    updater.start()  # checks GitHub for a new version now and then
    yield
    warm.cancel()
    if not updater.RESTART:  # an update restart leaves Ollama and ComfyUI running for the new version
        procs.shutdown()
    tts.stop()
    from . import sfx
    sfx.stop()
    from . import computer
    from .computer.engine import engine
    from .computer.pilot import pilot
    pilot.stop()
    await computer.close_all()
    await asyncio.to_thread(engine.stop)


app = FastAPI(title="Prism", lifespan=lifespan)


@app.middleware("http")
async def revalidate_static(request: Request, call_next):
    """Browsers cache ES modules aggressively; after an update a mix of old and new modules
    breaks the page. no-cache makes them re-check (a cheap 304 when nothing changed)."""
    response = await call_next(request)
    if request.url.path.startswith("/static/") and "immutable" not in response.headers.get("cache-control", ""):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.middleware("http")
async def guard(request: Request, call_next):
    """Refuse other hosts (DNS rebinding), other tailnet users and cross-site writes (CSRF).
    See remote.py."""
    why = await remote.check(request.method, request.headers)
    if why:
        log.warning("refused %s %s: %s", request.method, request.url.path, why)
        return JSONResponse({"detail": why}, status_code=403)
    path = request.url.path
    if path.startswith("/api/share/") and path != "/api/share/hello":
        # another of your computers borrowing this GPU: check its key, then serve the route it names (share.py)
        from . import share
        rest, why, who = await share.admit(request.method, path, request.headers)
        if why:
            log.warning("share: refused %s %s: %s", request.method, re.sub(r"/api/share/[^/]+", "/api/share/…", path), why)
            return JSONResponse({"detail": why}, status_code=403 if why != "Not found" else 404)
        request.scope["prism_borrower"] = who
        if not rest.startswith("/ollama"):
            request.scope["path"] = rest
            request.scope["raw_path"] = rest.encode()
    return await call_next(request)


def _asset_version() -> str:
    """Changes whenever any UI file changes, so the page never mixes old and new modules."""
    newest = max((p.stat().st_mtime_ns for p in config.WEB.rglob("*") if p.is_file()), default=0)
    return format(newest, "x")[-10:]


@app.get("/", response_class=HTMLResponse)
async def index():
    page = (config.WEB / "index.html").read_text(encoding="utf-8").replace("/static/", f"/static/v{_asset_version()}/")
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


@app.get("/manifest.webmanifest")
async def manifest():
    """Lets phones install Prism from the browser (Add to Home Screen) as a full-screen app."""
    icons = [
        {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        {"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
    ]
    return JSONResponse({
        "id": "/", "name": "Prism", "short_name": "Prism", "description": "Your local AI workstation",
        "start_url": "/#/chat", "scope": "/", "display": "standalone", "orientation": "any",
        "background_color": "#0b0d16", "theme_color": "#0b0d16", "icons": icons,
        "shortcuts": [
            {"name": "New chat", "url": "/#/chat"},
            {"name": "Image", "url": "/#/image"},
            {"name": "Video", "url": "/#/video"},
            {"name": "Speech", "url": "/#/speech"},
        ],
    }, media_type="application/manifest+json", headers={"Cache-Control": "no-cache"})


_HEX = set("0123456789abcdef")


@app.get("/static/v{ver}/{path:path}")
async def versioned_static(ver: str, path: str):
    root = config.WEB.resolve()
    # /static/vendor/x.js lands here too (ver="endor"): versions are hex (_asset_version), so serve
    # anything else as the plain path it is
    versioned = 0 < len(ver) <= 16 and set(ver) <= _HEX
    p = (root / (path if versioned else f"v{ver}/{path}")).resolve()
    if root not in p.parents or not p.is_file():
        raise HTTPException(404)
    cache = "public, max-age=31536000, immutable" if versioned else "no-cache"
    return FileResponse(p, headers={"Cache-Control": cache})


app.mount("/static", StaticFiles(directory=config.WEB), name="static")


def sse(gen):
    async def body():
        try:
            async for ev in gen:
                yield f"data: {json.dumps(ev)}\n\n"
        except asyncio.CancelledError:
            return
    return StreamingResponse(body(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- status & settings

@app.get("/api/ping")
async def ping():
    """Is Prism up? (Answers at once: /api/status waits on the engines, which on Windows can take seconds.)"""
    return {"ok": True}


@app.get("/api/status")
async def status():
    from . import borrow
    o_up, c_up = await asyncio.gather(procs.ollama_up(), procs.comfy_up())
    if borrow.wanted("media"):
        c_up = bool(borrow.STATE["connected"])
    return {
        "borrow": {"on": borrow.on(), "connected": borrow.STATE["connected"], "host": borrow.host_name() if borrow.on() else "",
                   "chat": borrow.wanted("chat"), "media": borrow.wanted("media"), "error": borrow.STATE["error"]},
        "ollama": {"up": o_up, "version": await ollama.version() if o_up else None, "error": procs.OLLAMA.last_error, "ours": procs.OLLAMA.started_by_us,
                   "starting": bool(procs.OLLAMA.starting and not procs.OLLAMA.starting.done())},
        "comfy": {"up": c_up, "dir": config.get("comfy_dir"), "error": procs.COMFY.last_error, "ours": procs.COMFY.started_by_us,
                  "starting": bool(procs.COMFY.starting and not procs.COMFY.starting.done())},
        "catalog": len(catalog.entries),
        "version": _version(),
    }


def _version() -> str:
    from . import updater
    return updater.VERSION["commit"]


# ---------------------------------------------------------------- updates

@app.get("/api/update")
async def update_info():
    from . import updater
    return updater.info()


@app.post("/api/update/{action}")
async def update_action(action: str):
    from . import updater
    if action == "check":
        await updater.check()
    elif action == "apply":
        try:
            await updater.apply()
        except RuntimeError as e:
            raise HTTPException(409, str(e))
    else:
        raise HTTPException(404)
    return updater.info()


@app.get("/api/system")
async def system():
    gpu = await procs.gpu_info()
    o_up, c_up = await asyncio.gather(procs.ollama_up(), procs.comfy_up())
    return {"gpu": gpu, "ram": procs.ram_info(), "running": await ollama.running() if o_up else [],
            "comfy_loaded": comfy.models_loaded, "comfy_vram": await comfy.vram_held() if c_up else 0}


@app.post("/api/engines/{name}/start")
async def start_engine(name: str):
    if name == "ollama":
        ok = await procs.ensure_ollama()
        return {"ok": ok, "error": procs.OLLAMA.last_error}
    if name == "comfy":
        try:
            await comfy.ensure()
            catalog.build(await comfy.object_info(refresh=True))
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}
    raise HTTPException(404)


@app.post("/api/engines/{name}/stop")
async def stop_engine(name: str):
    engine = {"ollama": procs.OLLAMA, "comfy": procs.COMFY}.get(name)
    if not engine:
        raise HTTPException(404)
    if not procs.stop(engine):
        raise HTTPException(409, f"{'Ollama' if name == 'ollama' else 'ComfyUI'} was started outside Prism, so Prism leaves it alone.")
    if name == "comfy":
        comfy.models_loaded = False
    return {"ok": True}


@app.post("/api/shutdown")
async def shutdown_server(request: Request):
    """Quit Prism (and the engines it started). Only from this computer: from a phone there'd
    be no way to start it again."""
    if remote.is_remote(request.headers) or (request.client.host if request.client else "") not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "Prism can only be stopped from this computer")
    from . import updater
    if updater.SERVER is not None:  # a clean stop, so the engines Prism started are stopped too (Windows has no SIGTERM)
        asyncio.get_running_loop().call_later(0.3, lambda: setattr(updater.SERVER, "should_exit", True))
    else:
        asyncio.get_running_loop().call_later(0.3, lambda: os.kill(os.getpid(), signal.SIGTERM))
    return {"ok": True}


@app.post("/api/vram/free")
async def free_vram():
    names = await ollama.unload_all() if await procs.ollama_up() else []
    await comfy.free()
    comfy.models_loaded = False
    from . import sfx
    if sfx.stop():
        names.append(sfx.TITLE)
    if tts.stop():
        names.append("speech engine")
    return {"unloaded": names}


@app.get("/api/mcp")
async def mcp_info():
    """How to add Prism's MCP server to Claude Code and Codex, and whether it's added already."""
    from . import mcp_setup
    return {**mcp_setup.claude(), "codex": mcp_setup.codex()}


@app.post("/api/mcp/codex")
async def mcp_add_codex(request: Request):
    """Add Prism to Codex's settings. Only from this computer: it changes a file on it."""
    from . import mcp_setup
    if remote.is_remote(request.headers) or (request.client.host if request.client else "") not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "Add Prism to Codex from this computer")
    try:
        return {**mcp_setup.claude(), "codex": mcp_setup.codex_add()}
    except RuntimeError as e:
        raise HTTPException(409, str(e))


@app.get("/api/settings")
async def get_settings():
    s = config.load()
    s["hf_token_set"] = bool(s.get("hf_token"))
    s["hf_token"] = ""
    s["runpod_key_set"] = bool(s.get("runpod_api_key"))
    s["runpod_api_key"] = ""
    s["cloud_token"] = ""
    s["tool_groups"] = TOOL_GROUPS
    return s


@app.put("/api/settings")
async def put_settings(req: Request):
    patch = await req.json()
    patch.pop("tool_groups", None)
    patch.pop("hf_token_set", None)
    patch.pop("runpod_key_set", None)
    patch.pop("cloud_token", None)
    patch.pop("cloud_pod_id", None)
    for secret in ("hf_token", "runpod_api_key"):
        if patch.get(secret) == "":
            patch.pop(secret)
    if patch.get("runpod_remove"):  # "Remove key"
        patch.pop("runpod_remove")
        patch["runpod_api_key"] = ""
        patch["cloud_on"] = False
    s = config.save(patch)
    if "cloud_on" in patch or "cloud_media" in patch or "cloud_chat" in patch:
        from . import cloud
        cloud.unroute()  # the next job picks the right place again
    s["hf_token"] = ""
    s["runpod_key_set"] = bool(s.get("runpod_api_key"))
    s["runpod_api_key"] = ""
    s["cloud_token"] = ""
    return s


# ---------------------------------------------------------------- cloud GPU (RunPod)

@app.get("/api/cloud")
async def cloud_status():
    from . import cloud
    return await cloud.status()


@app.get("/api/cloud/gpus")
async def cloud_gpus():
    from . import cloud
    try:
        return {"gpus": await cloud.gpus()}
    except cloud.CloudError as e:
        raise HTTPException(400, str(e))


@app.post("/api/cloud/{action}")
async def cloud_action(action: str, req: Request):
    from . import cloud
    body = await req.json() if req.headers.get("content-length") not in (None, "0") else {}
    try:
        if action == "start":
            if body.get("gpu"):
                config.save({k: v for k, v in {"cloud_gpu": body.get("gpu"), "cloud_type": body.get("cloud"),
                                               "cloud_disk_gb": body.get("disk")}.items() if v})
            pod = await cloud.find_pod()
            pod = await (cloud.create() if not pod else cloud.start())
            config.save({"cloud_on": True})
            asyncio.ensure_future(cloud.ensure("media" if config.get("cloud_media") else "chat"))  # set up and route in the background
        elif action == "stop":
            await cloud.stop()
        elif action == "delete":
            await cloud.delete()
        elif action == "log":
            import httpx
            url = cloud.gate_url()
            if not url:
                return {"log": ""}
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get(url + "/prism/log")
            return {"log": r.text if r.status_code == 200 else ""}
        else:
            raise HTTPException(404)
    except cloud.CloudError as e:
        raise HTTPException(400, str(e))
    return await cloud.status()


# ---------------------------------------------------------------- language models

@app.get("/api/system/scan")
async def system_scan():
    """The start-up helper: this computer's hardware and the models that suit it."""
    from . import advisor
    return await advisor.scan()


@app.get("/api/llm/models")
async def llm_models():
    try:
        models = await ollama.list_models()
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e), "models": []}, status_code=200)
    infos = await asyncio.gather(*(ollama.show(m["name"]) for m in models), return_exceptions=True)
    for m, info in zip(models, infos):
        if isinstance(info, dict):
            m.update({k: info.get(k) for k in ("capabilities", "tools", "vision", "thinking", "embedding", "context_max", "kv_bytes_per_token_f16")})
            m["effort"] = bool(info.get("effort_levels"))
    return {"models": models, "running": await ollama.running()}


@app.get("/api/llm/models/{name:path}/info")
async def llm_info(name: str):
    try:
        return await ollama.show(name)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(404, str(e))


@app.delete("/api/llm/models/{name:path}")
async def llm_delete(name: str):
    try:
        await ollama.delete(name)
        return {"ok": True}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e))


@app.post("/api/llm/pull")
async def llm_pull(req: Request):
    body = await req.json()
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "name required")
    job = get_manager().pull_ollama(name)
    return job.public()


@app.get("/api/llm/library")
async def llm_library(q: str = ""):
    return {"models": await library.ollama_library(q)}


@app.get("/api/llm/library/{name}/tags")
async def llm_library_tags(name: str):
    return {"tags": await library.ollama_tags(name)}


@app.get("/api/llm/hf")
async def llm_hf(q: str = ""):
    try:
        return {"models": await library.hf_search(q)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e))


@app.get("/api/llm/hf/{repo:path}/quants")
async def llm_hf_quants(repo: str):
    try:
        return await library.hf_quants(repo)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e))


@app.get("/api/llm/ollama-key")
async def llm_ollama_key():
    """Ollama's public key, which Hugging Face needs to let Ollama pull gated or private repos."""
    for home in (Path.home(), Path("/usr/share/ollama")):
        p = home / ".ollama" / "id_ed25519.pub"
        if p.is_file():
            return {"key": p.read_text(encoding="utf-8").strip()}
    raise HTTPException(404, "Ollama hasn't created its key yet. Start Ollama once, then try again.")


@app.post("/api/llm/unload")
async def llm_unload(req: Request):
    body = await req.json() if await req.body() else {}
    if body.get("name"):
        await ollama.unload(body["name"])
        return {"unloaded": [body["name"]]}
    return {"unloaded": await ollama.unload_all()}


@app.post("/api/llm/load")
async def llm_load(req: Request):
    """Load a model into memory now, so the next message starts instantly."""
    body = await req.json()
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "name required")
    s = config.load()
    if s.get("smart_vram") and (comfy.models_loaded or await comfy.vram_held() > 512 * 1024 * 1024):
        await comfy.free(force=True)
        comfy.models_loaded = False
    num_ctx = int(s.get("num_ctx") or 8192)
    try:
        info = await ollama.show(name)
        if info.get("context_max"):
            num_ctx = min(num_ctx, int(info["context_max"]))
    except Exception:  # noqa: BLE001
        pass
    try:
        await ollama.load(name, num_ctx, s.get("keep_alive", "15m"))
    except ollama.OllamaError as e:
        raise HTTPException(502, str(e))
    return {"running": await ollama.running()}


# ---------------------------------------------------------------- remote access (Tailscale)

@app.get("/api/remote")
async def remote_status(request: Request, refresh: bool = False):
    st = dict(await remote.status(refresh=refresh))
    st["via_remote"] = remote.is_remote(request.headers)
    st["viewer"] = request.headers.get("tailscale-user-login", "")
    st["local_port"] = remote.local_port()
    return st


@app.post("/api/remote/enable")
async def remote_enable(req: Request):
    body = await req.json() if await req.body() else {}
    if body.get("port"):
        port = int(body["port"])
        if not 1 <= port <= 65535:
            raise HTTPException(400, "Port must be between 1 and 65535")
        config.save({"remote_port": port})
    try:
        return await remote.enable()
    except remote.RemoteError as e:
        raise HTTPException(400, str(e))


@app.post("/api/remote/disable")
async def remote_disable():
    try:
        return await remote.disable()
    except remote.RemoteError as e:
        raise HTTPException(400, str(e))


@app.get("/api/remote/qr.svg")
async def remote_qr():
    import segno
    st = await remote.status()
    if not st.get("url"):
        raise HTTPException(404, "Remote access isn't set up")
    buf = io.BytesIO()
    segno.make(st["url"], error="m").save(buf, kind="svg", scale=6, border=2, dark="#0b0d12", light="#ffffff", xmldecl=False)
    return Response(buf.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- lend this GPU / borrow another (share.py, borrow.py)

@app.get("/api/share/hello")
async def share_hello():
    from . import share
    return share.hello()


@app.get("/api/share")
async def share_status():
    from . import share
    st = await remote.status()
    return {**share.status(), "remote": bool(st.get("enabled")), "remote_url": st.get("url") or "",
            "code": f"{st['url']}#{share.key()}" if st.get("url") and share.on() else ""}


@app.post("/api/share")
async def share_set(req: Request):
    from . import share
    if remote.is_remote(req.headers):
        raise HTTPException(403, "Turn GPU lending on or off on this computer itself.")
    b = await req.json()
    changes = {k: bool(b[k]) for k in ("share_on", "share_chat", "share_media") if k in b}
    if changes:
        config.save(changes)
    if b.get("new_key") or (config.get("share_on") and not share.key()):
        share.new_key()
        share.borrowers.clear()
    return await share_status()


@app.api_route("/api/share/{k}/ollama/{path:path}", methods=["GET", "POST", "DELETE", "HEAD"])
async def share_ollama(k: str, path: str, request: Request):
    """Another of your computers chatting with this one's models: pass the request to Ollama (the key
    was checked on the way in)."""
    from . import share
    if not (share.on() and config.get("share_chat") and hmac.compare_digest(k, share.key())):
        raise HTTPException(403, "Not shared")
    if path in ("api/chat", "api/generate", "api/embed", "api/embeddings") or path == "api/pull":
        await procs.ensure_ollama()
    if path in ("api/chat", "api/generate") and config.get("smart_vram") and comfy.models_loaded:
        await comfy.free(force=True)  # the card goes back to the language model, as for chats here
        comfy.models_loaded = False
    sent = await request.body()
    if path in ("api/chat", "api/generate"):
        ollama.used += 1
    if path in ("api/chat", "api/generate") and ollama.BATCH:
        sent = ollama.same_batch(sent)  # as this computer loaded it, so their chat and this one's don't reload it in turn
    client = httpx.AsyncClient(base_url=config.get("ollama_url").rstrip("/"), timeout=httpx.Timeout(None, connect=10))
    up = client.build_request(request.method, "/" + path, params=request.query_params, content=sent,
                              headers={"content-type": request.headers.get("content-type", "application/json")})
    try:
        r = await client.send(up, stream=True)
    except httpx.HTTPError as e:
        await client.aclose()
        raise HTTPException(502, f"Ollama isn't answering on this computer ({e.__class__.__name__})") from None

    async def body():
        try:
            async for chunk in r.aiter_raw():
                yield chunk
        finally:
            await r.aclose()
            await client.aclose()
    keep = {h: v for h, v in r.headers.items() if h.lower() in ("content-type",)}
    return StreamingResponse(body(), status_code=r.status_code, headers=keep)


@app.get("/api/borrow")
async def borrow_status():
    from . import borrow
    return borrow.status()


@app.post("/api/borrow/find")
async def borrow_find():
    from . import borrow
    try:
        return {"computers": await borrow.find()}
    except borrow.BorrowError as e:
        raise HTTPException(409, str(e)) from None


@app.post("/api/borrow/connect")
async def borrow_connect(req: Request):
    from . import borrow
    b = await req.json()
    try:
        return await borrow.connect(b.get("code") or b.get("url") or "", b.get("key") or "")
    except borrow.BorrowError as e:
        raise HTTPException(409, str(e)) from None


@app.post("/api/borrow/disconnect")
async def borrow_disconnect():
    from . import borrow
    return borrow.disconnect()


@app.post("/api/borrow")
async def borrow_set(req: Request):
    from . import borrow
    b = await req.json()
    changes = {k: bool(b[k]) for k in ("borrow_chat", "borrow_media") if k in b}
    if "borrow_name" in b:
        changes["borrow_name"] = str(b["borrow_name"] or "")[:64]
    if changes:
        config.save(changes)
    return await borrow.refresh()


# ---------------------------------------------------------------- media models

@app.get("/api/media/catalog")
async def media_catalog(refresh: bool = False):
    from . import borrow
    if borrow.wanted("media"):  # another computer's GPU: its models, as it has them
        if refresh or not borrow.CACHE["catalog"] or time.time() - borrow.STATE["checked"] > 20:
            await borrow.refresh()
        items = borrow.CACHE["catalog"] or []
        return {"templates": [{**e, "borrowed": borrow.host_name()} for e in items], "ready": bool(items),
                "comfy_dir": None, "borrowed": borrow.host_name(), "error": borrow.STATE["error"]}
    oi = None
    if refresh or not catalog.entries:
        try:
            if await procs.comfy_up():
                oi = await comfy.object_info(refresh=refresh)
        except Exception:
            oi = None
        oi = oi or comfy.cached_object_info()
        if oi:
            catalog.build(oi)
    idx = file_index()
    items = [e for e in catalog.list(idx) if e.get("supported")]
    dl = get_manager()
    for e in items:
        j = dl.active_for("tpl:" + e["id"])
        e["download"] = j.public() if j else None
        e.pop("problems", None)
    from . import cloud
    if cloud.wanted("media"):  # on the cloud GPU every ComfyUI model can run: its files download there when first used
        for e in items:
            if not e["ready"] and e.get("supported") and not e.get("engine"):
                e["ready"], e["cloud"] = True, True
    return {"templates": items, "ready": bool(catalog.entries), "comfy_dir": config.get("comfy_dir")}


@app.get("/api/media/thumb/{name}")
async def media_thumb(name: str):
    p = thumbnail_path(name.split(":", 1)[-1])  # your own workflows reuse the official thumbnail
    if not p:
        from . import borrow
        if borrow.wanted("media"):  # this computer has no ComfyUI templates: the other computer's picture
            try:
                r = await borrow.forward("GET", f"/api/media/thumb/{name}")
                return Response(r.content, media_type=r.headers.get("content-type", "image/webp"), headers={"Cache-Control": "max-age=86400"})
            except Exception:
                pass
        raise HTTPException(404)
    return FileResponse(p, headers={"Cache-Control": "max-age=86400"})


@app.post("/api/media/download")
async def media_download(req: Request):
    body = await req.json()
    from . import borrow
    if borrow.wanted("media"):  # the model goes onto the computer that runs it
        try:
            return (await borrow.forward("POST", "/api/media/download", json=body)).json()
        except borrow.BorrowError as e:
            raise HTTPException(409, str(e)) from None
    tid = body.get("template")
    e = catalog.get(tid)
    if not e:
        raise HTTPException(404, "unknown model")
    missing = [f for f in e["files"] if not f["present"]]
    if not missing:
        return {"ok": True, "already": True}
    no_url = [f["name"] for f in missing if not f.get("url")]
    if no_url:
        raise HTTPException(400, f"No download link for: {', '.join(no_url)}")
    root = models_root()
    files = [{"url": f["url"], "dest": str(root / f["directory"] / f["name"]), "name": f["name"]} for f in missing]
    job = get_manager().download_files(e["title"], "tpl:" + tid, files, meta={"template": tid})
    return job.public()


@app.get("/api/media/files")
async def media_files():
    """Every model file in ComfyUI's models folder, with the templates that use it."""
    root = models_root()
    idx = file_index()
    users: dict[str, list[str]] = {}
    for e in catalog.entries.values():
        for f in e.get("files", []):
            users.setdefault(f["name"].split("/")[-1], []).append(e["title"])
    out = []
    for name, paths in idx.items():
        for p in paths:
            try:
                st = p.stat()
            except OSError:
                continue
            if st.st_size < 1024 * 1024:
                continue
            out.append({"name": name, "path": str(p.relative_to(root)), "size": st.st_size,
                        "folder": p.relative_to(root).parts[0], "used_by": sorted(set(users.get(name, [])))[:12]})
    out.sort(key=lambda x: (x["folder"], x["name"]))
    return {"files": out, "root": str(root)}


@app.delete("/api/media/files")
async def media_file_delete(path: str):
    root = models_root().resolve()
    p = (root / path).resolve()
    if root not in p.parents or not p.is_file():
        raise HTTPException(400, "not a model file")
    p.unlink()
    comfy.invalidate()
    return {"ok": True}


# ---------------------------------------------------------------- downloads

@app.get("/api/downloads")
async def downloads():
    return {"jobs": get_manager().list()}


@app.get("/api/downloads/events")
async def download_events():
    mgr = get_manager()
    q = mgr.subscribe()

    async def gen():
        try:
            for j in mgr.list():
                yield j
            while True:
                try:
                    yield await asyncio.wait_for(q.get(), 15)
                except asyncio.TimeoutError:
                    yield {"type": "ping"}
        finally:
            mgr.unsubscribe(q)
    return sse(gen())


@app.post("/api/downloads/{job_id}/cancel")
async def download_cancel(job_id: str):
    return {"ok": get_manager().cancel(job_id)}


@app.post("/api/downloads/clear")
async def download_clear():
    get_manager().clear_finished()
    return {"ok": True}


# ---------------------------------------------------------------- generation (studio)

@app.post("/api/generate")
async def generate(req: Request):
    body = await req.json()
    tid = body.get("template")
    if tid not in catalog.entries:
        raise HTTPException(404, "unknown model")
    images = [media_path(r) for r in body.get("images", []) if r]
    images = [p for p in images if p]
    values = {k: body.get(k) for k in ("prompt", "negative_prompt", "width", "height", "seed", "steps", "cfg", "seconds", "fps", "length", "turbo",
                                       "category", "lyrics", "scale", "reprompt", "detail", "faces", "texture_size", "uv_method", "resolution",
                                       "remove_background", "model3d", "endless")}
    values["videos"] = [str(p) for p in (media_path(r) for r in body.get("videos") or [] if r) if p]
    count = 1 if values.get("endless") else max(1, min(int(body.get("count") or 1), 8))
    jobs = []
    for i in range(count):
        v = dict(values)
        if v.get("seed") not in (None, "", -1) and i:
            v["seed"] = int(v["seed"]) + i
        jobs.append(generator.start(tid, v, images, source="lent" if req.scope.get("prism_borrower") else "studio").public())
    return {"jobs": jobs}


@app.get("/api/generate/jobs")
async def generate_jobs():
    return {"jobs": generator.list()}


@app.get("/api/generate/jobs/{job_id}")
async def generate_job(job_id: str):
    job = generator.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "no such job")
    return job.public(with_preview=job.status == "running")


@app.get("/api/generate/events")
async def generate_events():
    q = generator.subscribe()

    async def gen():
        try:
            while True:
                try:
                    yield await asyncio.wait_for(q.get(), 15)
                except asyncio.TimeoutError:
                    yield {"type": "ping"}
        finally:
            generator.unsubscribe(q)
    return sse(gen())


@app.post("/api/generate/{job_id}/cancel")
async def generate_cancel(job_id: str):
    await generator.cancel(job_id)
    return {"ok": True}


# ---------------------------------------------------------------- gallery & files

@app.get("/api/gallery")
async def gallery(kind: str = "", q: str = ""):
    items = gallery_list()
    if kind:
        items = [i for i in items if i.get("kind") == kind]
    if q:
        ql = q.lower()
        items = [i for i in items if ql in (i.get("prompt") or "").lower() or ql in (i.get("model") or "").lower()]
    for i in items:
        if i.get("kind") == "3d" and (p := _poster(i.get("id", ""))) and p.exists():
            i["poster"] = f"/media/poster/{i['id']}.webp?v={int(p.stat().st_mtime)}"
    return {"items": items}


@app.delete("/api/gallery/{gid}")
async def gallery_remove(gid: str):
    return {"ok": gallery_delete(gid)}


@app.get("/media/gallery/{name}")
async def gallery_file(name: str):
    p = (config.GALLERY_DIR / name).resolve()
    if p.parent != config.GALLERY_DIR.resolve() or not p.exists():
        raise HTTPException(404)
    return FileResponse(p, headers={"Cache-Control": "max-age=31536000, immutable"})


EXPORTS = {"glb": "model/gltf-binary", "obj": "model/obj", "stl": "model/stl", "ply": "application/ply", "off": "text/plain"}


@app.get("/api/gallery/{gid}/export")
async def gallery_export(gid: str, format: str = "glb"):
    """A 3D model in another format. OBJ comes zipped with its material and textures; STL and PLY are shape only."""
    meta = gallery_get(gid)
    fmt = format.lower()
    if not meta or meta.get("kind") != "3d" or fmt not in EXPORTS:
        raise HTTPException(404)
    src = config.GALLERY_DIR / meta["file"]
    stem = re.sub(r"[^\w-]+", "-", (meta.get("prompt") or gid)[:40]).strip("-") or gid
    if fmt == "glb":
        return FileResponse(src, filename=f"{stem}.glb", media_type=EXPORTS[fmt])
    out = config.CACHE_DIR / "exports" / f"{gid}.{fmt}{'.zip' if fmt == 'obj' else ''}"

    def convert():
        import trimesh
        out.parent.mkdir(parents=True, exist_ok=True)
        scene = trimesh.load(str(src), force="scene")
        if fmt == "obj":  # OBJ keeps its materials and textures in side files: ship them together
            import io
            import zipfile
            files = trimesh.exchange.obj.export_obj(scene, include_texture=True, return_texture=True, mtl_name=f"{stem}.mtl")
            text, extras = files if isinstance(files, tuple) else (files, {})
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(f"{stem}.obj", text)
                for name, data in extras.items():
                    z.writestr(name, data)
        else:
            mesh = scene.to_geometry() if hasattr(scene, "to_geometry") else scene.dump(concatenate=True)
            mesh.export(str(out), file_type=fmt)

    if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
        try:
            await asyncio.to_thread(convert)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(500, f"Couldn't convert it to {fmt.upper()}: {e}") from None
    name = f"{stem}.{fmt}" + (".zip" if fmt == "obj" else "")
    return FileResponse(out, filename=name, media_type="application/zip" if fmt == "obj" else EXPORTS[fmt])


THUMBS = config.CACHE_DIR / "thumbs"


@app.get("/media/thumb/{name}")
async def gallery_thumb(name: str, w: int = 640):
    """A small copy of a gallery picture for the grids: decoding the 1-4 MP originals made scrolling stutter."""
    p = (config.GALLERY_DIR / name).resolve()
    if p.parent != config.GALLERY_DIR.resolve() or not p.exists():
        raise HTTPException(404)
    if p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
        return FileResponse(p)
    w = 384 if w <= 384 else 640 if w <= 640 else 960
    THUMBS.mkdir(parents=True, exist_ok=True)
    t = THUMBS / f"{p.stem}-{w}.webp"
    if not t.exists() or t.stat().st_mtime < p.stat().st_mtime:
        def make():
            from PIL import Image
            with Image.open(p) as im:
                im.thumbnail((w, w * 3), Image.LANCZOS)
                im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB").save(t, "WEBP", quality=86, method=4)
        await asyncio.to_thread(make)
    return FileResponse(t, media_type="image/webp", headers={"Cache-Control": "max-age=31536000, immutable"})


POSTERS = config.CACHE_DIR / "posters"


def _poster(gid: str) -> Path | None:
    return POSTERS / f"{gid}.webp" if re.fullmatch(r"g_[0-9a-f]{6,32}", gid or "") else None


@app.put("/api/gallery/{gid}/poster")
async def gallery_poster_save(gid: str, request: Request):
    """A still of a 3D model, taken by the page the first time it shows the model. Grids show the
    still and run the live 3D view only while it's pointed at: a live view per tile made them crawl."""
    p = _poster(gid)
    meta = gallery_get(gid) if p else None
    if not meta or meta.get("kind") != "3d":
        raise HTTPException(404)
    data = await request.body()
    if not data or len(data) > 6_000_000:
        raise HTTPException(400, "That isn't a picture")

    def save():
        from PIL import Image
        POSTERS.mkdir(parents=True, exist_ok=True)
        with Image.open(io.BytesIO(data)) as im:
            im.thumbnail((640, 640), Image.LANCZOS)
            tmp = p.with_suffix(".part")
            im.convert("RGBA").save(tmp, "WEBP", quality=86, method=4)
            os.replace(tmp, p)
    try:
        await asyncio.to_thread(save)
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "That isn't a picture") from None
    return {"ok": True, "poster": f"/media/poster/{gid}.webp?v={int(p.stat().st_mtime)}"}


@app.get("/media/poster/{name}")
async def gallery_poster(name: str):
    p = _poster(name.removesuffix(".webp"))
    if not p or not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/webp", headers={"Cache-Control": "max-age=31536000, immutable"})


@app.get("/media/uploads/{name}")
async def upload_file(name: str):
    p = (config.UPLOADS_DIR / name).resolve()
    if p.parent != config.UPLOADS_DIR.resolve() or not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@app.get("/api/sandbox/{chat_id}/{name}")
async def sandbox_file(chat_id: str, name: str):
    base = (config.SANDBOX_DIR / chat_id).resolve()
    p = (base / name).resolve()
    if p.parent != base or not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@app.delete("/api/uploads/{aid}")
async def upload_delete(aid: str):
    if not re.fullmatch(r"att_[0-9a-f]+", aid):
        raise HTTPException(400, "not an upload")
    gone = [p.unlink() or p.name for p in config.UPLOADS_DIR.glob(aid + ".*")]
    return {"ok": bool(gone)}


@app.post("/api/uploads")
async def uploads(files: list[UploadFile] = File(...)):
    out = []
    for f in files:
        ext = Path(f.filename or "file").suffix.lower()[:10]
        aid = "att_" + uuid.uuid4().hex[:10]
        dest = config.UPLOADS_DIR / f"{aid}{ext}"
        with open(dest, "wb") as fh:
            shutil.copyfileobj(f.file, fh)
        mime = f.content_type or mimetypes.guess_type(f.filename or "")[0] or ""
        item = {"id": aid, "name": f.filename, "file": dest.name, "size": dest.stat().st_size, "url": f"/media/uploads/{dest.name}"}
        if mime.startswith("image/"):
            item["kind"] = "image"
        elif ext in TEXT_EXT or mime.startswith("text/"):
            item["kind"] = "text"
            item["text"] = dest.read_text(encoding="utf-8", errors="replace")[:200_000]
        elif ext == ".pdf":
            item["kind"] = "file"
            item["text"] = _pdf_text(dest)
            if item["text"]:
                item["kind"] = "text"
        else:
            item["kind"] = "file"
        out.append(item)
    return {"files": out}


def _pdf_text(p: Path) -> str:
    try:
        from pypdf import PdfReader
        r = PdfReader(str(p))
        return "\n\n".join((pg.extract_text() or "") for pg in r.pages[:200])[:200_000]
    except Exception:
        return ""


# ---------------------------------------------------------------- chats

@app.get("/api/chats")
async def chat_list():
    chats.purge_temporary(older_than=24 * 3600)
    items = chats.list_all()
    for c in items:
        c["running"] = bool(agent.get_active(c["id"]))
    return {"chats": items}


@app.post("/api/chats")
async def chat_new(req: Request):
    body = await req.json()
    s = config.load()
    settings = body.get("settings") or {}
    if body.get("mode") == "code" and not settings.get("workspace"):
        settings["workspace"] = s.get("workspace")
    c = chats.new(body.get("mode", "chat"), body.get("model") or s.get("default_model", ""), body.get("title", ""), settings,
                  temporary=bool(body.get("temporary")))
    return c


@app.get("/api/chats/{cid}")
async def chat_get(cid: str):
    c = chats.get(cid)
    if not c:
        raise HTTPException(404)
    r = agent.get_active(cid)
    c["active_run"] = {"id": r.id, "seq": len(r.events)} if r else None
    return c


@app.patch("/api/chats/{cid}")
async def chat_patch(cid: str, req: Request):
    c = chats.get(cid)
    if not c:
        raise HTTPException(404)
    body = await req.json()
    for k in ("title", "model", "pinned", "mode"):
        if k in body:
            c[k] = body[k]
    if "settings" in body:
        c["settings"] = {**c.get("settings", {}), **body["settings"]}
    chats.save(c)
    return c


@app.delete("/api/chats/{cid}")
async def chat_delete(cid: str):
    agent.stop(cid)
    return {"ok": chats.delete(cid)}


@app.post("/api/chats/{cid}/send")
async def chat_send(cid: str, req: Request):
    body = await req.json()
    c = chats.get(cid)
    if not c:
        raise HTTPException(404)
    if body.get("model") and body["model"] != c.get("model"):
        c["model"] = body["model"]
        chats.save(c)
    user_msg = None
    content = body.get("content", "")
    # /goal <what to achieve>: the agent keeps working (and testing) until it calls finish_goal
    # /goal clear: drop it.  /goal on its own: say what the goal is
    gm = re.match(r"^\s*/goal\b\s*(.*)$", content, re.S)
    if gm and not body.get("regenerate"):
        text = gm.group(1).strip()
        if text.lower() in ("clear", "stop", "off", "cancel", "none"):
            c["goal"] = None
            chats.save(c)
            return {"run": None, "user": None, "goal": None}
        if not text:
            return {"run": None, "user": None, "goal": c.get("goal")}
        c["goal"] = {"text": text[:4000], "status": "active", "set": time.time()}
        chats.save(c)
        content = f"Goal: {text}"
    if not body.get("regenerate"):
        user_msg = {"id": uuid.uuid4().hex[:10], "role": "user", "content": content,
                    "attachments": body.get("attachments", []), "created": time.time(), **({"goal": True} if gm else {})}
        for a in user_msg["attachments"]:
            a.pop("b64", None)
    else:
        # drop the last assistant reply and answer the last user message again
        while c["messages"] and c["messages"][-1].get("role") == "assistant":
            c["messages"].pop()
        chats.save(c)
    if body.get("edit_from"):
        idx = next((i for i, m in enumerate(c["messages"]) if m.get("id") == body["edit_from"]), None)
        if idx is not None:
            c["messages"] = c["messages"][:idx]
            chats.save(c)
    try:
        run = await agent.start(cid, user_msg)
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"run": run.id, "user": user_msg, "goal": c.get("goal")}


@app.get("/api/runs/{run_id}/events")
async def run_events(run_id: str, start: int = 0):
    r = agent.runs.get(run_id)
    if not r:
        raise HTTPException(404)
    return sse(r.stream(start))


@app.post("/api/chats/{cid}/stop")
async def chat_stop(cid: str):
    return {"ok": agent.stop(cid)}


# ---------------------------------------------------------------- speech (Breeze TTS 2, Qwen3-TTS, ZONOS3-Mini)

@app.get("/api/tts")
async def tts_status():
    return await tts.overview()


@app.post("/api/tts/speak")
async def tts_speak(req: Request):
    """Speak text and keep the clip in the gallery."""
    b = await req.json()
    try:
        return await tts.speak_to_gallery((b.get("text") or "").strip(), b.get("voice"), b.get("instruction"),
                                          b.get("cfg"), b.get("seed"), source=b.get("source") or "studio",
                                          model=b.get("model"), language=b.get("language"),
                                          mood=b.get("mood"), pace=b.get("pace"))
    except tts.TTSError as e:
        raise HTTPException(409, str(e)) from None


@app.post("/api/tts/say")
async def tts_say(req: Request):
    """Speak text and play it right away (Read aloud in Chat); nothing is saved."""
    b = await req.json()
    text = tts.speakable(b.get("text") or "") if b.get("markdown") else (b.get("text") or "").strip()
    try:
        wav, info = await tts.synthesize(text[:6000], b.get("voice") or config.get("tts_voice"), b.get("instruction"),
                                         model=b.get("model"), language=b.get("language"))
    except tts.TTSError as e:
        raise HTTPException(409, str(e)) from None
    return Response(wav, media_type="audio/wav", headers={"X-Seconds": str(info["seconds"]), "Cache-Control": "no-store"})


@app.post("/api/tts/voices")
async def tts_add_voice(name: str = Form(...), transcript: str = Form(""), instruction: str = Form(""),
                        audio: UploadFile | None = File(None), from_gallery: str = Form("")):
    """A cloned voice: an uploaded clip and its words, or a clip already in the gallery."""
    from . import borrow
    if borrow.wanted("media"):  # the voice lives on the computer that speaks
        try:
            if from_gallery:
                meta = gallery_get(from_gallery)
                if not meta or meta.get("kind") != "audio":
                    raise HTTPException(400, "That gallery item isn't a speech clip.")
                try:  # a long generated clip: its first passages, cut here
                    data, words = tts.reference_from_clip((config.GALLERY_DIR / meta["file"]).read_bytes(), meta.get("segments"), meta.get("prompt") or "")
                except tts.TTSError as e:
                    raise HTTPException(400, str(e)) from None
                clip, transcript = ("voice.wav", data), transcript or words
            elif audio is not None:
                clip = (audio.filename or "voice.wav", await audio.read())
            else:
                raise HTTPException(400, "Add a clip of the voice, or pick one from the gallery.")
            return await borrow.add_voice(name, transcript, instruction, clip)
        except borrow.BorrowError as e:
            raise HTTPException(400, str(e)) from None
    try:
        if from_gallery:
            meta = gallery_get(from_gallery)
            if not meta or meta.get("kind") != "audio":
                raise tts.TTSError("That gallery item isn't a speech clip.")
            data, words = tts.reference_from_clip((config.GALLERY_DIR / meta["file"]).read_bytes(), meta.get("segments"), meta.get("prompt") or "")
            transcript = transcript or words
        elif audio is not None:
            data = await audio.read()
            if (audio.filename or "").lower().endswith(".wav"):
                data, _ = tts.reference_from_clip(data, None, transcript)  # refuses clips over 20 s
        else:
            raise tts.TTSError("Add a clip of the voice, or pick one from the gallery.")
        if len(data) > 30 * 1024 * 1024:
            raise tts.TTSError("Keep the voice clip short: 5 to 20 seconds of clean speech.")
        return tts.add_voice(name, data, transcript, instruction)
    except tts.TTSError as e:
        raise HTTPException(400, str(e)) from None


@app.delete("/api/tts/voices/{vid}")
async def tts_delete_voice(vid: str):
    from . import borrow
    if borrow.wanted("media"):
        try:
            return await borrow.delete_voice(vid)
        except borrow.BorrowError as e:
            raise HTTPException(400, str(e)) from None
    return {"ok": tts.delete_voice(vid)}


@app.post("/api/tts/stop")
async def tts_stop():
    return {"ok": tts.stop()}


@app.post("/api/chats/{cid}/compact")
async def chat_compact(cid: str):
    """Summarise the conversation so far so the model starts the next reply from the summary."""
    try:
        part = await agent.compact_now(cid)
    except KeyError:
        raise HTTPException(404) from None
    except (RuntimeError, ValueError, ollama.OllamaError) as e:
        raise HTTPException(409, str(e)) from None
    return {"ok": True, "before": part.get("before"), "after": part.get("after")}


@app.post("/api/runs/{run_id}/approve")
async def run_approve(run_id: str, req: Request):
    body = await req.json()
    return {"ok": agent.answer_approval(run_id, body.get("id"), body.get("decision", "deny"))}


# ---------------------------------------------------------------- computer (an AI using the mouse and keyboard)

def _pilot():
    from .computer.pilot import pilot
    return pilot


def _screen(kind: str | None):
    from . import computer
    return computer.get(kind or _pilot().kind)


@app.get("/api/computer")
async def computer_status(kind: str = ""):
    from . import computer
    p = _pilot()
    kind = kind or p.kind
    try:
        scr = await _screen(kind).status()
    except Exception as e:  # noqa: BLE001
        scr = {"state": "idle", "error": str(e)}
    return {"pilot": p.status(), "screen": {**scr, "kind": kind}, "available": computer.available()}


@app.post("/api/computer/connect")
async def computer_connect(req: Request):
    from .computer import ScreenError
    body = await req.json()
    kind = body.get("kind") or "desktop"
    try:
        screen = {**await _screen(kind).connect(), "kind": kind}
    except ScreenError as e:
        raise HTTPException(409, str(e))
    _warm_soon()
    return {"screen": screen}


_warming: set = set()


def _warm_soon():
    """Load the model in the background, so the first step of a task doesn't wait for it."""
    t = asyncio.create_task(_pilot().warm())
    _warming.add(t)
    t.add_done_callback(_warming.discard)


@app.post("/api/computer/disconnect")
async def computer_disconnect(req: Request):
    body = await req.json()
    kind = body.get("kind") or _pilot().kind
    if _pilot().busy() and _pilot().kind == kind:
        _pilot().stop()
    await _screen(kind).disconnect()
    return {"ok": True}


@app.post("/api/computer/task")
async def computer_task(req: Request):
    body = await req.json()
    text = (body.get("text") or "").strip()
    if not text:
        raise HTTPException(400, "Say what to do")
    return await _pilot().start(text[:4000], body.get("kind") or "desktop")


@app.post("/api/computer/attend")
async def computer_attend(req: Request):
    """You're about to say something (the bar opened, or it's listening): read the screen ahead."""
    try:
        body = await req.json()
    except ValueError:
        body = {}
    _pilot().attend(str(body.get("kind") or ""))
    return {"ok": True}


@app.get("/api/voice")
async def voice_status():
    from . import voice
    return voice.status()


@app.post("/api/voice/install")
async def voice_install():
    """Set up speech recognition: adds its packages and downloads its model (about 215 MB, once)."""
    from . import voice
    return await voice.install()


@app.post("/api/voice/transcribe")
async def voice_transcribe(req: Request, hint: str = ""):
    """A recording (WAV, WebM, MP4...) in the body; what was said comes back."""
    from . import voice
    from .computer import speak
    audio = await req.body()
    if not audio:
        raise HTTPException(400, "No recording")
    if len(audio) > 20 * 1024 * 1024:
        raise HTTPException(413, "That recording is too long")
    try:
        t0 = time.time()
        text = await voice.transcribe(audio, hint[:200])
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    except Exception as e:  # noqa: BLE001
        log.warning("speech recognition failed: %s", e)
        raise HTTPException(422, f"Couldn't read that recording ({e.__class__.__name__}).")
    if speak.own_words(text):  # the microphone heard its own voice
        return {"text": "", "own": True, "ms": round((time.time() - t0) * 1000)}
    if text:
        speak.quiet()  # you're talking: it stops talking
    return {"text": text, "ms": round((time.time() - t0) * 1000)}


@app.post("/api/voice/quiet")
async def voice_quiet():
    """Stop speaking (you're about to talk)."""
    from .computer import speak
    speak.quiet()
    return {"ok": True}


@app.get("/api/computer/marks")
async def computer_marks(kind: str = ""):
    """The notes and drawings the model has put on a screen (the Computer bar draws them)."""
    p = _pilot()
    kind = "practice" if (kind or p.kind) == "practice" else "desktop"
    return {"kind": kind, "marks": list(p.marks.get(kind, {}).values())}


@app.post("/api/computer/marks/clear")
async def computer_marks_clear(req: Request):
    body = await req.json()
    kind = "practice" if (body.get("kind") or _pilot().kind) == "practice" else "desktop"
    ids = [str(i) for i in (body.get("ids") or [])][:200]
    return {"cleared": _pilot().clear_marks(kind, ids or None)}


@app.post("/api/computer/{action}")
async def computer_control(action: str, req: Request):
    p = _pilot()
    body = {}
    if action in ("answer", "pause"):
        try:
            body = await req.json()
        except ValueError:
            body = {}
    if action == "stop":
        return {"ok": p.stop()}
    if action == "pause":
        reason = str(body.get("reason") or "").strip()[:200]
        p.pause(*([reason] if reason else []))
        return p.status()
    if action == "resume":
        p.do_resume()
        return p.status()
    if action == "answer":
        return {"ok": p.answer(str(body.get("id") or ""), body.get("value"))}
    if action == "clear":
        return {"run": p.clear()}
    if action == "warm":
        _warm_soon()
        return {"ok": True}
    raise HTTPException(404)


@app.get("/api/computer/log")
async def computer_log(since: int = 0):
    """The pilot's events as JSON (for the MCP server, which can't follow an event stream)."""
    log_ = _pilot().log
    return {"run": log_.id, "events": log_.events[max(0, since):], "next": len(log_.events), "pilot": _pilot().status()}


@app.get("/api/computer/events")
async def computer_events(run: str = "", start: int = 0):
    log_ = _pilot().log
    return sse(log_.stream(start if run == log_.id else 0))


@app.get("/api/computer/frame.jpg")
async def computer_frame(kind: str = "", w: int = 0):
    from .computer import ScreenError, resize_jpeg
    scr = _screen(kind)
    try:
        data = await scr.frame()
    except ScreenError as e:
        raise HTTPException(409, str(e))
    if w:
        data, _ = await asyncio.to_thread(resize_jpeg, data, max(160, min(w, 2560)), 78)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/computer/stream")
async def computer_stream(request: Request, kind: str = "", w: int = 1280, fps: float = 8):
    """The screen, live, as an MJPEG stream an <img> can show."""
    from .computer import ScreenError, resize_jpeg
    scr = _screen(kind)
    gap = 1 / max(0.5, min(fps, 15))
    side = max(160, min(w, 2560))

    async def frames():
        # each picture is followed at once by the next boundary: browsers only draw a part once they see where it ends
        yield b"--frame\r\n"
        last, sent = None, 0.0
        while not await request.is_disconnected():
            t = time.time()
            try:
                data = await scr.frame()
            except ScreenError:
                await asyncio.sleep(1)
                if (await scr.status()).get("state") != "live":
                    return
                continue
            if data != last or t - sent > 5:  # a still screen isn't sent again, except now and then to keep the line open
                last, sent = data, t
                small, _ = await asyncio.to_thread(resize_jpeg, data, side, 76)
                yield (b"Content-Type: image/jpeg\r\nContent-Length: " + str(len(small)).encode()
                       + b"\r\n\r\n" + small + b"\r\n--frame\r\n")
            await asyncio.sleep(max(0.01, gap - (time.time() - t)))
    return StreamingResponse(frames(), media_type="multipart/x-mixed-replace; boundary=frame",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- memory

@app.get("/api/memory")
async def memory():
    return {"items": load_memories()}


@app.delete("/api/memory/{mid}")
async def memory_delete(mid: int):
    save_memories([m for m in load_memories() if m.get("id") != mid])
    return {"ok": True}


@app.post("/api/memory")
async def memory_add(req: Request):
    body = await req.json()
    items = load_memories()
    items.append({"id": int(time.time() * 1000), "text": (body.get("text") or "")[:500], "created": time.time()})
    save_memories(items)
    return {"items": items}


# ---------------------------------------------------------------- project files (code mode)

def _ws_path(root: str, path: str = "") -> tuple[Path, Path]:
    base = Path(root or config.get("workspace")).expanduser().resolve()
    p = (base / path).resolve() if path else base
    if p != base and base not in p.parents:
        raise HTTPException(400, "outside project")
    return base, p


@app.get("/api/fs/tree")
async def fs_tree(root: str = "", path: str = ""):
    base, p = _ws_path(root, path)
    if not p.exists():
        base.mkdir(parents=True, exist_ok=True)
    if not p.is_dir():
        raise HTTPException(400, "not a folder")
    items = []
    try:
        for e in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            if e.name in (".git", "node_modules", "__pycache__", ".venv", "venv", ".DS_Store"):
                continue
            items.append({"name": e.name, "path": str(e.relative_to(base)), "dir": e.is_dir(),
                          "size": e.stat().st_size if e.is_file() else None})
    except OSError as e:
        raise HTTPException(400, str(e))
    return {"root": str(base), "path": str(p.relative_to(base)) if p != base else "", "items": items}


@app.get("/api/fs/file")
async def fs_file(path: str, root: str = ""):
    base, p = _ws_path(root, path)
    if not p.is_file():
        raise HTTPException(404)
    if p.stat().st_size > 3_000_000:
        return {"path": path, "binary": True, "size": p.stat().st_size}
    data = p.read_bytes()
    if b"\0" in data[:8000]:
        return {"path": path, "binary": True, "size": len(data)}
    return {"path": path, "content": data.decode(errors="replace"), "size": len(data)}


@app.put("/api/fs/file")
async def fs_save(req: Request):
    body = await req.json()
    base, p = _ws_path(body.get("root", ""), body["path"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body.get("content", ""), encoding="utf-8", newline="")
    return {"ok": True}


@app.get("/api/fs/raw")
async def fs_raw(path: str, root: str = ""):
    base, p = _ws_path(root, path)
    if not p.is_file():
        raise HTTPException(404)
    return FileResponse(p)


@app.get("/api/fs/browse")
async def fs_browse(path: str = ""):
    """Folder picker for choosing a project."""
    p = Path(path).expanduser() if path else Path.home()
    p = p.resolve()
    if not p.is_dir():
        raise HTTPException(400, "not a folder")
    dirs = []
    try:
        for e in sorted(p.iterdir(), key=lambda x: x.name.lower()):
            if e.is_dir() and not e.name.startswith("."):
                dirs.append({"name": e.name, "path": str(e)})
    except PermissionError:
        pass
    return {"path": str(p), "parent": str(p.parent) if p.parent != p else None, "dirs": dirs[:500],
            "is_project": any((p / m).exists() for m in (".git", "package.json", "pyproject.toml", "Cargo.toml", "go.mod", "requirements.txt"))}
