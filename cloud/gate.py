"""The front door of Prism's cloud engine (runs on the RunPod pod, port 8000).

Everything goes through /t/<token>/…, and anything else gets a 404, so only your Prism can use the GPU:
  /t/<token>/comfy/…     ComfyUI (HTTP and its websocket)
  /t/<token>/ollama/…    Ollama (streamed)
  /t/<token>/prism/status       setup state, GPU, disk, downloads
  /t/<token>/prism/fetch  POST  {"files": [{"url", "dir", "name"}], "hf_token"}: download model files into ComfyUI
  /t/<token>/prism/log          the end of the setup log
"""

import asyncio
import hmac
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import aiohttp
from aiohttp import web

TOKEN = os.environ.get("PRISM_TOKEN", "")
W = Path(os.environ.get("PRISM_WORKSPACE", "/workspace"))
MODELS = Path(os.environ.get("PRISM_MODELS", W / "ComfyUI" / "models"))
UPSTREAM = {"comfy": f"http://127.0.0.1:{os.environ.get('COMFY_PORT', '8188')}",
            "ollama": f"http://127.0.0.1:{os.environ.get('OLLAMA_PORT', '11434')}"}
HOP = {"host", "connection", "keep-alive", "transfer-encoding", "upgrade", "content-length", "accept-encoding",
       "proxy-connection", "te", "trailer", "sec-websocket-key", "sec-websocket-version", "sec-websocket-extensions"}
downloads: dict = {}  # name -> {"done", "total", "status", "error"}
queue: asyncio.Queue = asyncio.Queue()


def _ok(req) -> bool:
    return bool(TOKEN) and hmac.compare_digest(req.match_info.get("token", ""), TOKEN)


async def proxy(req: web.Request):
    if not _ok(req):
        raise web.HTTPNotFound()
    base = UPSTREAM[req.match_info["svc"]]
    url = f"{base}/{req.match_info['tail']}" + (f"?{req.query_string}" if req.query_string else "")
    headers = {k: v for k, v in req.headers.items() if k.lower() not in HOP}
    sess: aiohttp.ClientSession = req.app["session"]
    if req.headers.get("upgrade", "").lower() == "websocket":
        ws = web.WebSocketResponse(max_msg_size=0, heartbeat=20)
        await ws.prepare(req)
        async with sess.ws_connect(url.replace("http", "ws", 1), max_msg_size=0, heartbeat=20) as up:
            async def pump(src, dst):
                async for m in src:
                    if m.type == aiohttp.WSMsgType.TEXT:
                        await dst.send_str(m.data)
                    elif m.type == aiohttp.WSMsgType.BINARY:
                        await dst.send_bytes(m.data)
                    else:
                        break
            tasks = [asyncio.ensure_future(pump(ws, up)), asyncio.ensure_future(pump(up, ws))]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in tasks:
                t.cancel()
        return ws
    async with sess.request(req.method, url, headers=headers, data=req.content if req.can_read_body else None,
                            allow_redirects=False, timeout=aiohttp.ClientTimeout(total=None, sock_read=3600)) as r:
        out = web.StreamResponse(status=r.status, headers={k: v for k, v in r.headers.items() if k.lower() not in HOP})
        await out.prepare(req)
        async for chunk in r.content.iter_any():
            await out.write(chunk)  # streamed: Ollama's replies and pulls arrive as they're made
        await out.write_eof()
        return out


def _gpu() -> dict | None:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5).stdout.strip().splitlines()[0]
        name, used, total, util = [x.strip() for x in out.split(",")]
        return {"name": name, "vram_used": int(used) * 2**20, "vram_total": int(total) * 2**20, "util": int(util)}
    except Exception:
        return None


async def status(req):
    if not _ok(req):
        raise web.HTTPNotFound()
    try:
        state = (W / "prism" / "state").read_text().strip()
    except OSError:
        state = "Setting up"
    du = shutil.disk_usage(W if W.exists() else "/")
    return web.json_response({"state": state, "gpu": _gpu(), "disk_free": du.free, "disk_total": du.total,
                              "downloads": downloads, "time": time.time()})


async def log(req):
    if not _ok(req):
        raise web.HTTPNotFound()
    try:
        text = (W / "prism" / "boot.log").read_text(errors="replace")[-8000:]
    except OSError:
        text = ""
    return web.Response(text=text)


def _safe(dir_: str, name: str) -> Path:
    p = (MODELS / dir_ / name).resolve()
    if MODELS.resolve() not in p.parents:
        raise web.HTTPBadRequest(text="bad path")
    return p


async def fetch(req):
    if not _ok(req):
        raise web.HTTPNotFound()
    body = await req.json()
    tok = body.get("hf_token") or ""
    have, queued = [], []
    for f in body.get("files", []):
        dest = _safe(f["dir"], f["name"])
        if dest.exists():
            have.append(f["name"])
            continue
        if downloads.get(f["name"], {}).get("status") in ("queued", "downloading"):
            queued.append(f["name"])
            continue
        downloads[f["name"]] = {"done": 0, "total": 0, "status": "queued", "error": ""}
        await queue.put((f["url"], dest, f["name"], tok))
        queued.append(f["name"])
    return web.json_response({"have": have, "queued": queued})


async def worker(app):
    sess: aiohttp.ClientSession = app["session"]
    while True:
        url, dest, name, tok = await queue.get()
        d = downloads[name]
        d["status"] = "downloading"
        part = dest.with_name(dest.name + ".part")
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            headers = {"Authorization": f"Bearer {tok}"} if tok and "huggingface.co" in url else {}
            async with sess.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=None, sock_read=300)) as r:
                if r.status >= 400:
                    raise RuntimeError(f"HTTP {r.status}" + (" (this model needs a Hugging Face token)" if r.status in (401, 403) else ""))
                d["total"] = int(r.headers.get("content-length") or 0)
                with open(part, "wb") as fh:
                    async for chunk in r.content.iter_chunked(4 << 20):
                        fh.write(chunk)
                        d["done"] += len(chunk)
            part.replace(dest)
            d["status"] = "done"
        except Exception as e:  # noqa: BLE001
            d["status"], d["error"] = "error", str(e)[:300]
            part.unlink(missing_ok=True)


async def on_start(app):
    app["session"] = aiohttp.ClientSession(auto_decompress=False)
    app["worker"] = asyncio.ensure_future(worker(app))


async def on_stop(app):
    app["worker"].cancel()
    await app["session"].close()


async def nothing(req):
    raise web.HTTPNotFound()


def main():
    app = web.Application(client_max_size=1024**3)
    app.router.add_get("/t/{token}/prism/status", status)
    app.router.add_get("/t/{token}/prism/log", log)
    app.router.add_post("/t/{token}/prism/fetch", fetch)
    app.router.add_route("*", "/t/{token}/{svc:comfy|ollama}/{tail:.*}", proxy)
    app.router.add_route("*", "/{tail:.*}", nothing)
    app.on_startup.append(on_start)
    app.on_cleanup.append(on_stop)
    web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PRISM_GATE_PORT", "8000")), access_log=None)


if __name__ == "__main__":
    main()
