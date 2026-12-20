"""ComfyUI client: object_info, queueing prompts, live progress and previews over the websocket."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import struct
import time
import uuid
from pathlib import Path

import httpx
import websockets

from . import config, procs

log = logging.getLogger("prism.comfy")


class ComfyError(Exception):
    pass


class Comfy:
    def __init__(self):
        self.client_id = "prism-" + uuid.uuid4().hex[:8]
        self._oi: dict | None = None
        self._oi_time = 0.0
        self.listeners: dict[str, asyncio.Queue] = {}
        self.ws_task: asyncio.Task | None = None
        self.ws_ready = asyncio.Event()
        self.current_prompt: str | None = None
        self.models_loaded = False  # whether ComfyUI may be holding VRAM

    @property
    def url(self) -> str:
        return config.get("comfy_url").rstrip("/")

    async def ensure(self):
        if not await procs.ensure_comfy():
            raise ComfyError(procs.COMFY.last_error or "ComfyUI is not running")
        if not self.ws_task or self.ws_task.done():
            self.ws_ready.clear()
            self.ws_task = asyncio.create_task(self._ws_loop())
        try:
            await asyncio.wait_for(self.ws_ready.wait(), 15)
        except asyncio.TimeoutError:
            raise ComfyError("could not connect to ComfyUI's websocket")

    async def object_info(self, refresh: bool = False) -> dict:
        if self._oi is not None and not refresh and time.time() - self._oi_time < 600:
            return self._oi
        await self.ensure()
        async with httpx.AsyncClient(timeout=120) as c:
            r = await c.get(self.url + "/object_info")
            r.raise_for_status()
            self._oi = r.json()
            self._oi_time = time.time()
            if "comfy_url" not in config.OVERRIDES:  # the cache is this computer's ComfyUI
                (config.CACHE_DIR / "object_info.json").write_text(json.dumps(self._oi), encoding="utf-8")
        return self._oi

    def cached_object_info(self) -> dict | None:
        if self._oi is not None:
            return self._oi
        cache = config.CACHE_DIR / "object_info.json"
        if cache.exists():
            try:
                self._oi = json.loads(cache.read_text(encoding="utf-8"))
                self._oi_time = 0
                return self._oi
            except Exception:
                return None
        return None

    def invalidate(self):
        self._oi_time = 0

    def invalidate_connection(self):
        """ComfyUI moved (to or from the cloud GPU): reconnect, and read its nodes again."""
        if self.ws_task and not self.ws_task.done():
            self.ws_task.cancel()
        self.ws_task = None
        self.ws_ready.clear()
        self._oi, self._oi_time = None, 0.0

    async def upload_image(self, path: Path) -> str:
        await self.ensure()
        name = f"prism_{uuid.uuid4().hex[:8]}{path.suffix.lower() or '.png'}"
        async with httpx.AsyncClient(timeout=60) as c:
            with open(path, "rb") as fh:
                r = await c.post(self.url + "/upload/image", files={"image": (name, fh, "application/octet-stream")},
                                 data={"overwrite": "true", "type": "input"})
            r.raise_for_status()
            d = r.json()
            return (d.get("subfolder") + "/" if d.get("subfolder") else "") + d["name"]

    async def queue(self, prompt: dict) -> str:
        await self.ensure()
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(self.url + "/prompt", json={"prompt": prompt, "client_id": self.client_id})
            if r.status_code >= 400:
                raise ComfyError(_format_prompt_error(r))
            data = r.json()
            if data.get("node_errors"):
                # ComfyUI queues the outputs that validated and silently drops the rest
                await self.interrupt(data.get("prompt_id"))
                raise ComfyError(_format_prompt_error(r))
            pid = data["prompt_id"]
        self.models_loaded = True
        return pid

    async def history(self, prompt_id: str) -> dict:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.get(f"{self.url}/history/{prompt_id}")
            r.raise_for_status()
            return r.json().get(prompt_id, {})

    async def view(self, filename: str, subfolder: str, kind: str) -> bytes:
        async with httpx.AsyncClient(timeout=300) as c:
            r = await c.get(self.url + "/view", params={"filename": filename, "subfolder": subfolder, "type": kind})
            r.raise_for_status()
            return r.content

    async def interrupt(self, prompt_id: str | None = None):
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                if prompt_id:
                    await c.post(self.url + "/queue", json={"delete": [prompt_id]})
                await c.post(self.url + "/interrupt", json={"prompt_id": prompt_id} if prompt_id else {})
        except Exception:
            pass

    async def vram_held(self) -> int:
        """Bytes of VRAM ComfyUI's torch allocator is holding right now."""
        try:
            async with httpx.AsyncClient(timeout=3) as c:
                r = await c.get(self.url + "/system_stats")
                devs = r.json().get("devices") or []
                return int(sum(d.get("torch_vram_total", 0) for d in devs))
        except Exception:
            return 0

    async def free(self, force: bool = False):
        """Unload models and free VRAM (used before the LLM needs the card)."""
        if not await procs.comfy_up():
            self.models_loaded = False
            return
        if not force and not self.models_loaded and await self.vram_held() < 512 * 1024 * 1024:
            return
        try:
            async with httpx.AsyncClient(timeout=30) as c:
                await c.post(self.url + "/free", json={"unload_models": True, "free_memory": True})
            for _ in range(20):  # /free is asynchronous: wait until the memory is actually back
                if await self.vram_held() < 512 * 1024 * 1024:
                    break
                await asyncio.sleep(0.25)
            self.models_loaded = False
        except Exception:
            pass

    # ---- websocket
    async def _ws_loop(self):
        ws_url = self.url.replace("http", "ws", 1) + f"/ws?clientId={self.client_id}"
        while True:
            try:
                async with websockets.connect(ws_url, max_size=None, ping_interval=20) as ws:
                    self.ws_ready.set()
                    async for msg in ws:
                        if isinstance(msg, bytes):
                            self._on_binary(msg)
                        else:
                            try:
                                self._on_json(json.loads(msg))
                            except Exception:
                                log.exception("bad ws message")
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                was_ready = self.ws_ready.is_set()
                self.ws_ready.clear()
                (log.info if was_ready else log.debug)("comfy websocket closed: %s", e)
                for q in self.listeners.values():
                    q.put_nowait({"type": "ws_lost"})
                await asyncio.sleep(2)
                if not await procs.comfy_up():
                    await asyncio.sleep(3)

    def _dispatch(self, pid: str | None, ev: dict):
        if pid and pid in self.listeners:
            self.listeners[pid].put_nowait(ev)

    def _on_json(self, m: dict):
        t = m.get("type")
        d = m.get("data") or {}
        pid = d.get("prompt_id")
        if t == "execution_start":
            self.current_prompt = pid
        if t == "executing" and d.get("node") is None and pid == self.current_prompt:
            self.current_prompt = None
        self._dispatch(pid, {"type": t, **d})

    def _on_binary(self, b: bytes):
        if len(b) < 8:
            return
        (event,) = struct.unpack(">I", b[:4])
        pid = self.current_prompt
        if event == 1:
            (fmt,) = struct.unpack(">I", b[4:8])
            data = b[8:]
            mime = "image/png" if fmt == 2 else "image/jpeg"
        elif event == 4:
            (mlen,) = struct.unpack(">I", b[4:8])
            try:
                meta = json.loads(b[8:8 + mlen])
            except Exception:
                meta = {}
            pid = meta.get("prompt_id") or pid
            data = b[8 + mlen:]
            mime = meta.get("image_type") or "image/jpeg"
        else:
            return
        self._dispatch(pid, {"type": "preview", "data_url": f"data:{mime};base64," + base64.b64encode(data).decode()})

    def listen(self, prompt_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self.listeners[prompt_id] = q
        return q

    def unlisten(self, prompt_id: str):
        self.listeners.pop(prompt_id, None)


def _format_prompt_error(r: httpx.Response) -> str:
    try:
        d = r.json()
    except Exception:
        return r.text[:500]
    err = d.get("error") or {}
    msgs = [err.get("message", "")]
    if err.get("details"):
        msgs.append(err["details"])
    for nid, ne in (d.get("node_errors") or {}).items():
        for e in ne.get("errors", [])[:3]:
            msgs.append(f"{ne.get('class_type', nid)}: {e.get('message', '')} {e.get('details', '')}".strip())
    return " | ".join(m for m in msgs if m)[:1200]


comfy = Comfy()
