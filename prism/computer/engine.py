"""Freefall's engine (vendor/freefall, MIT) as a program Prism starts, and the model it plans with.

Freefall is a small WebSocket server that only the app that started it can use (a token proves it). It
asks for its model over HTTP; that goes to ModelDoor, a door on this computer only (with its own key)
that passes the request to Ollama with Prism's settings, so the model Prism picked, its context size and
a borrowed GPU all work. Freefall gets none of your API keys, and nothing it does leaves this computer.
"""

from __future__ import annotations

import asyncio
import atexit
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

from .. import config, ollama, system
from .video import TOLD, Video

log = logging.getLogger("prism.computer")

VENDOR = Path(__file__).resolve().parents[2] / "vendor"
if str(VENDOR) not in sys.path:
    sys.path.append(str(VENDOR))  # for freefall.commands and freefall.instant: how its lines are read

APP_ROLE, BRAIN_ROLE = b"freefall owner app\n", b"freefall owner brain\n"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Engine:
    """The running engine. One for the whole program; it starts again when its settings change."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.port = 0
        self.token = ""
        self.settings: dict = {}

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    async def ensure(self, settings: dict) -> bool:
        """Start it with these settings (FREEFALL_* names). True when it was (re)started."""
        if self.running() and settings == self.settings:
            return False
        await asyncio.to_thread(self.stop)
        self.port, self.token, self.settings = _free_port(), secrets.token_hex(32), dict(settings)
        home = config.DATA / "freefall"
        home.mkdir(parents=True, exist_ok=True)
        # none of your keys go to it, and none of your own Freefall settings change it
        env = {k: v for k, v in os.environ.items() if not k.upper().endswith(("_API_KEY", "_TOKEN")) and not k.startswith("FREEFALL_")}
        env.update({f"FREEFALL_{k.upper()}": str(v) for k, v in settings.items()}, FREEFALL_OWNER_TOKEN=self.token,
                   FREEFALL_EXIT_WITH_APP="1", FREEFALL_DATA_DIR=str(home), OPENAI_COMPATIBLE_API_KEY=settings["door_key"],
                   PYTHONPATH=str(VENDOR), PYTHONUTF8="1", PYTHONUNBUFFERED="1")
        env.pop("FREEFALL_DOOR_KEY", None)
        logs = config.DATA / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        out = open(logs / "freefall.log", "ab")
        try:
            self.proc = subprocess.Popen([sys.executable, "-m", "freefall", "serve", "--port", str(self.port)], cwd=home, env=env,
                                         stdin=subprocess.PIPE, stdout=out, stderr=out, **system.detached())
        finally:
            out.close()
        t0 = time.time()
        while time.time() - t0 < 25:
            if self.proc.poll() is not None:
                raise RuntimeError("Freefall didn't start; data/logs/freefall.log says why.")
            try:
                _, w = await asyncio.open_connection("127.0.0.1", self.port)
                w.close()
                return True
            except OSError:
                await asyncio.sleep(0.05)
        raise RuntimeError("Freefall took too long to start.")

    def stop(self):
        p, self.proc = self.proc, None
        try:
            self._end(p)
        finally:
            for end in (".sock", ".json"):  # its way in for Freefall's own commands; it doesn't always tidy it up
                with contextlib.suppress(OSError):
                    (Path.home() / ".freefall" / f"control-{self.port}{end}").unlink()

    @staticmethod
    def _end(p):
        if p is None or p.poll() is not None:
            return
        try:
            p.stdin.close()  # it ends when this closes, so it never outlives Prism, even after a crash
            p.wait(3)
        except (OSError, subprocess.TimeoutExpired):
            p.kill()
            p.wait(3)

    def proof(self) -> tuple[dict, str]:
        """What shows the engine we started it, and what it answers when it's the one we started."""
        nonce = secrets.token_hex(24)

        def sign(role):
            return hmac.new(self.token.encode(), role + nonce.encode(), hashlib.sha256).hexdigest()
        return {"owner_nonce": nonce, "owner_proof": sign(APP_ROLE)}, sign(BRAIN_ROLE)


engine = Engine()
atexit.register(engine.stop)


class ModelDoor:
    """The engine's way to the model: OpenAI-style chat requests in, Ollama's answers out."""

    def __init__(self, prepare, on_request=None, on_text=None, on_done=None):
        self.prepare = prepare  # -> (the request's own Ollama fields), once the model is ready
        self.on_request, self.on_text, self.on_done = on_request, on_text, on_done
        self.key = secrets.token_hex(24)
        self.system = ""  # Freefall's instructions, as last sent: what every request starts with
        self.read = b""   # the picture the model has already read
        self.reading = asyncio.Lock()
        self.live = False      # show it the screen as video (video.py), not one picture at a time
        self.video = Video()
        self.used = -1         # ollama.used when it last read the video: if that moved on, someone else had the model
        self.seen_at = 0.0
        self.answering = 0
        self.server: asyncio.Server | None = None
        self.port = 0

    async def open(self):
        if self.server is None:
            self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0, limit=2**20)
            self.port = self.server.sockets[0].getsockname()[1]

    def close(self):
        if self.server:
            self.server.close()
            self.server = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    async def _serve(self, r: asyncio.StreamReader, w: asyncio.StreamWriter):
        try:
            head = (await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 20)).decode("latin-1").split("\r\n")
            headers = {k.strip().lower(): v.strip() for k, _, v in (h.partition(":") for h in head[1:] if h)}
            if not hmac.compare_digest(headers.get("authorization", ""), f"Bearer {self.key}"):
                w.write(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            n = int(headers.get("content-length") or 0)
            if not head[0].startswith("POST /v1/chat/completions ") or not 0 < n < 40 * 2**20:
                w.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            body = json.loads(await asyncio.wait_for(r.readexactly(n), 60))
            w.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n")
            await self._answer(body, w)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError, ValueError) as e:
            log.debug("the engine's model request ended: %s", e)
        finally:
            try:
                await w.drain()
                w.close()
            except (ConnectionError, OSError):
                pass

    @property
    def occupied(self) -> bool:
        """The model is reading or writing for the engine."""
        return self.answering > 0 or self.reading.locked()

    def _room(self, fields: dict) -> int:
        """Tokens the video may take: the rest is for the instructions, your words and the answer."""
        return max(1500, min(10000, int((fields.get("options") or {}).get("num_ctx") or 8192) - 5500))

    def _fresh(self):
        """Someone else used the model, or it was a while ago: what it saw is gone, and reading it all again would
        cost seconds, so the video starts over."""
        if self.used != ollama.used or (self.video.frames and time.time() - self.seen_at > 120):
            self.video.clear()

    async def read_ahead(self, jpeg: bytes, fields: dict):
        """Have the model read the instructions and this picture now, so when you say what you want only your
        words are left to read (0.3 s instead of 1.5 on a model that's partly outside the graphics card)."""
        async with self.reading:
            if not self.system or self.answering:
                return
            if self.live:
                self._fresh()
                if jpeg == self.video.last:
                    return
                self.video.add(jpeg, self._room(fields) * 2 // 3, keep=2)  # so a task starts with room to spare
                options = {**(fields.get("options") or {}), "temperature": 0, "num_predict": 1}
                try:
                    async for _ in ollama.chat_stream({"messages": self._watched(), **fields, "options": options}):
                        pass
                except BaseException:
                    self.video.drop(jpeg)
                    raise
                self.used, self.seen_at = ollama.used, time.time()
                return
            if jpeg == self.read:
                return
            msgs = to_ollama([{"role": "system", "content": self.system}, {"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}},
                {"type": "text", "text": "Task:"}]}], first=True)
            options = {**(fields.get("options") or {}), "temperature": 0, "num_predict": 1}
            async for _ in ollama.chat_stream({"messages": msgs, **fields, "options": options}):
                pass
            self.read = jpeg

    def _watched(self) -> list[dict]:
        return [{"role": "system", "content": self.system + TOLD}, *self.video.messages()]

    async def _with_video(self, messages: list[dict], fields: dict) -> list[dict]:
        """The engine's request with the video in place of its screenshot (`messages`: to_ollama's, picture and words
        together). Its screenshot is the last frame; usually the model has read that already."""
        words = {**messages[-1], "content": re.sub(r", captured at t=[\d.]+s", "", messages[-1]["content"])}  # the engine's own clock
        images = words.pop("images", None) or []
        async with self.reading:  # a frame it's reading now is most likely the one
            self._fresh()
            if len(images) > 1:  # it asked to look closer: those pictures stay together, as it numbers them
                return [*self._watched(), {**words, "images": images}]
            if images:
                jpeg = base64.b64decode(images[0])
                if jpeg != self.video.last:
                    self.video.add(jpeg, self._room(fields))
            return [*self._watched(), words]

    async def _answer(self, body: dict, w: asyncio.StreamWriter):
        async def send(ev):
            w.write(b"data: " + (ev if isinstance(ev, bytes) else json.dumps(ev).encode()) + b"\n\n")
            await w.drain()

        def chunk(**kw):
            return {"id": "prism", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}, "finish_reason": None, **kw}]}

        t0, usage = time.time(), {}
        self.answering += 1
        ready = asyncio.ensure_future(self.prepare())
        try:
            while not (await asyncio.wait({ready}, timeout=5))[0]:
                w.write(b": loading the model\n\n")  # keeps the line open
                await w.drain()
            fields = ready.result()
            if self.on_request:
                self.on_request()
            asked = body.get("messages") or []
            messages = to_ollama(asked, first=not self.live and "Confirmed commands: none" in str((asked or [""])[-1]))
            self.system = next((m["content"] for m in messages if m["role"] == "system"), "")
            if self.live and messages:
                messages = await self._with_video(messages, fields)
            self.read = b""  # the next picture replaces the one it read ahead
            options = {**(fields.pop("options", None) or {}), "temperature": body.get("temperature", 0.2),
                       "stop": ["<tool_call>"]}  # some models slip into their own way of calling tools
            options["num_predict"] = int(body.get("max_tokens") or 600) + (2000 if fields.get("think") else 0)
            begun = False
            async for ev in ollama.chat_stream({"messages": messages, **fields, "options": options}):
                if not begun:
                    begun, self.used, self.seen_at = True, ollama.used, time.time()
                text = (ev.get("message") or {}).get("content")
                if text:
                    if self.on_text:
                        self.on_text(text)
                    await send(chunk(delta={"content": text}))
                if ev.get("done"):
                    usage = {"prompt_tokens": ev.get("prompt_eval_count") or 0, "completion_tokens": ev.get("eval_count") or 0}
                    await send(chunk(finish_reason="length" if ev.get("done_reason") == "length" else "stop"))
            await send({"id": "prism", "choices": [], "usage": usage})
            await send(b"[DONE]")
        except (ollama.OllamaError, RuntimeError, OSError) as e:
            if isinstance(e, ConnectionError):
                raise
            await send({"error": {"message": str(e) or type(e).__name__}})
        finally:
            self.answering -= 1
            ready.cancel()
            if self.on_done:
                self.on_done(round((time.time() - t0) * 1000), usage)


def to_ollama(messages: list[dict], first: bool = False) -> list[dict]:
    """OpenAI-style messages (text and image parts) as Ollama's. For a task's first step the picture gets a
    message of its own, before the words: only then does the model remember having read it when the words
    change. Later steps keep them together: apart, it often took a finished task for an unfinished one (5 of
    10 against 10 of 10 right with Qwen4 35B)."""
    out = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            out.append({"role": m["role"], "content": c})
            continue
        images = [p["image_url"]["url"].partition("base64,")[2] for p in c or [] if p.get("type") == "image_url"]
        if images and first:
            out.append({"role": m["role"], "content": "The screen now:", "images": images})
            images = []
        msg = {"role": m["role"], "content": "\n".join(p.get("text", "") for p in c or [] if p.get("type") == "text")}
        out.append({**msg, **({"images": images} if images else {})})
    return out
