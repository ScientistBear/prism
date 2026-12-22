"""Thin async client for the Ollama HTTP API."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import AsyncIterator

import httpx

from . import config, procs

_show_cache: dict[str, tuple[float, dict]] = {}


def base() -> str:
    return config.get("ollama_url").rstrip("/")


class OllamaError(Exception):
    pass


async def _client(timeout=30) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=base(), timeout=timeout)


async def ensure() -> None:
    if not await procs.ensure_ollama():
        raise OllamaError(procs.OLLAMA.last_error or "Ollama is not running")


async def version() -> str | None:
    try:
        async with await _client(3) as c:
            r = await c.get("/api/version")
            return r.json().get("version")
    except Exception:
        return None


async def list_models() -> list[dict]:
    await ensure()
    async with await _client() as c:
        r = await c.get("/api/tags")
        r.raise_for_status()
        models = r.json().get("models", [])
    out = []
    for m in models:
        d = m.get("details") or {}
        out.append({
            "name": m["name"],
            "size": m.get("size", 0),
            "modified": m.get("modified_at"),
            "family": d.get("family"),
            "params": d.get("parameter_size"),
            "quant": d.get("quantization_level"),
            "format": d.get("format"),
        })
    out.sort(key=lambda x: x["name"])
    return out


def _ctx_from_info(info: dict) -> dict:
    mi = info.get("model_info") or {}
    arch = mi.get("general.architecture", "")

    def g(key, default=None):
        return mi.get(f"{arch}.{key}", default)

    ctx_max = g("context_length") or next((v for k, v in mi.items() if k.endswith(".context_length")), None)
    layers = g("block_count")
    heads = g("attention.head_count")
    kv_heads = g("attention.head_count_kv") or heads
    emb = g("embedding_length")
    key_len = g("attention.key_length")
    val_len = g("attention.value_length")
    if isinstance(heads, list):
        heads = max(heads) if heads else None
    if isinstance(kv_heads, list):
        kv_heads = max(kv_heads) if kv_heads else None
    head_dim = key_len or (emb // heads if emb and heads else None)
    # bytes of K+V per token at f16
    kv_per_token = None
    if layers and kv_heads and head_dim:
        kv_per_token = 2 * layers * kv_heads * ((head_dim + (val_len or head_dim)) / 2) * 2
    sliding = g("attention.sliding_window")
    return {"context_max": ctx_max, "kv_bytes_per_token_f16": kv_per_token, "layers": layers, "sliding_window": sliding}


def _think_history(info: dict, caps: list) -> str | None:
    """How to give a thinking model its earlier reasoning back (see chats.to_ollama).

    Models that run on the GGUF's own Jinja chat template ignore Ollama's `thinking` field; their
    template reads reasoning from <think> tags in the content instead. Ollama's own Go templates
    and built-in renderers take the `thinking` field.
    """
    if "thinking" not in caps:
        return None
    tpl = info.get("template") or ""
    jinja = info.get("template_source") == "gguf_chat_template" or "{%" in tpl
    if jinja:
        return "content" if "</think>" in tpl else None
    return "field"


_EFFORT_ORDER = ["minimal", "low", "medium", "high", "xhigh", "max"]


def _template_efforts(tpl: str) -> list[str] | None:
    """The efforts a template says it accepts, lowest first ("off" aside), when it lists them:
    `reasoning_effort not in ('xhigh', 'high', 'low', 'off')` -> ['low', 'high', 'xhigh']."""
    m = re.search(r"reasoning_effort\s+(?:not\s+)?in\s*[(\[]([^)\]]*)[)\]]", tpl)
    if not m:
        return None
    names = set(re.findall(r"['\"]([a-z]+)['\"]", m.group(1)))
    return [n for n in _EFFORT_ORDER if n in names] or None


def _effort_levels(info: dict, caps: list) -> dict | None:
    """Prism's low/medium/high effort -> the `think` value to send, for models that take one.

    Ollama hands a string `think` to a GGUF template as `reasoning_effort`. Qwen3.8-style templates
    accept low, medium and xhigh, and default to xhigh, which asks the model to double-check
    everything: on agent work it can think for many thousands of tokens without acting. Their
    "high" is plain `think: true` (a literal "high" makes the template raise an error).
    Templates that list other efforts get Prism's three spread over their own scale: Qwen4 takes
    low, high and xhigh (no medium, which it rejects), so medium -> high and high -> xhigh.
    """
    if "thinking" not in caps:
        return None
    tpl = info.get("template") or ""
    if "reasoning_effort" in tpl:
        own = _template_efforts(tpl)
        if own and "medium" not in own:
            middle = own[len(own) // 2] if len(own) >= 3 else own[-1]
            return {"low": own[0], "medium": middle, "high": own[-1]}
        return {"low": "low", "medium": "medium", "high": True}
    if (info.get("details") or {}).get("family", "").startswith("gptoss"):
        return {"low": "low", "medium": "medium", "high": "high"}
    return None


def think_value(info: dict, think: bool, effort: str | None):
    """The `think` field for a chat request."""
    if not think:
        return False
    levels = info.get("effort_levels") or {}
    return levels.get(effort or "medium", True) if levels else True


async def show(name: str) -> dict:
    now = time.time()
    hit = _show_cache.get(name)
    if hit and now - hit[0] < 300:
        return hit[1]
    await ensure()
    async with await _client() as c:
        r = await c.post("/api/show", json={"model": name})
        if r.status_code == 404:
            raise OllamaError(f"model '{name}' is not installed")
        r.raise_for_status()
        info = r.json()
    caps = info.get("capabilities") or []
    d = info.get("details") or {}
    out = {
        "name": name,
        "capabilities": caps,
        "tools": "tools" in caps,
        "vision": "vision" in caps,
        "thinking": "thinking" in caps,
        "embedding": "embedding" in caps and "completion" not in caps,
        "family": d.get("family"),
        "params": d.get("parameter_size"),
        "quant": d.get("quantization_level"),
        "parameters": info.get("parameters", ""),
        "template": (info.get("template") or "")[:4000],
        "think_history": _think_history(info, caps),
        "effort_levels": _effort_levels(info, caps),
        "license": (info.get("license") or "")[:400],
        **_ctx_from_info(info),
    }
    _show_cache[name] = (now, out)
    return out


async def running() -> list[dict]:
    try:
        async with await _client(5) as c:
            r = await c.get("/api/ps")
            r.raise_for_status()
            return [
                {"name": m["name"], "size": m.get("size", 0), "vram": m.get("size_vram", 0),
                 "expires": m.get("expires_at"), "context": m.get("context_length")}
                for m in r.json().get("models", [])
            ]
    except Exception:
        return []


async def unload(name: str) -> None:
    try:
        async with await _client(30) as c:
            await c.post("/api/generate", json={"model": name, "keep_alive": 0})
    except Exception:
        pass


async def load(name: str, num_ctx: int, keep_alive: str = "15m") -> None:
    """Load a model with the context size chats will use, without generating anything."""
    await ensure()
    async with await _client(900) as c:
        r = await c.post("/api/generate", json={"model": name, "keep_alive": keep_alive, "options": _batched(name, {"num_ctx": num_ctx})})
        if r.status_code >= 400:
            try:
                raise OllamaError(r.json().get("error") or r.text)
            except ValueError:
                raise OllamaError(r.text) from None


async def unload_all(wait: float = 20) -> list[str]:
    """Unload every model and wait until Ollama has actually released the VRAM."""
    names = [m["name"] for m in await running()]
    for n in names:
        await unload(n)
    if names:
        deadline = time.time() + wait
        while time.time() < deadline and await running():
            await asyncio.sleep(0.25)
        await asyncio.sleep(0.5)  # the runner process exits a moment after /api/ps empties
    return names


async def delete(name: str) -> None:
    await ensure()
    async with await _client() as c:
        r = await c.request("DELETE", "/api/delete", json={"model": name})
        if r.status_code >= 400:
            raise OllamaError(r.text)
    _show_cache.pop(name, None)


async def pull(name: str) -> AsyncIterator[dict]:
    await ensure()
    async with httpx.AsyncClient(base_url=base(), timeout=httpx.Timeout(None, connect=10)) as c:
        async with c.stream("POST", "/api/pull", json={"model": name, "stream": True}) as r:
            if r.status_code >= 400:
                body = await r.aread()
                raise OllamaError(body.decode(errors="replace"))
            async for line in r.aiter_lines():
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if ev.get("error"):
                    raise OllamaError(ev["error"])
                yield ev


BATCH: dict[str, int] = {}  # models the Computer tab loaded with a bigger batch: everything asks for the same, or Ollama reloads


def _batched(name: str, options: dict | None) -> dict:
    return {**({"num_batch": BATCH[name]} if name in BATCH else {}), **(options or {})}


def same_batch(body: bytes) -> bytes:
    """A request as sent, asking for the batch size its model is loaded with (unless it names one)."""
    try:
        d = json.loads(body)
        if d.get("model") not in BATCH:
            return body
        return json.dumps({**d, "options": _batched(d["model"], d.get("options"))}).encode()
    except (ValueError, AttributeError, TypeError):
        return body


used = 0  # goes up with every request to a model, so the Computer tab knows if its model still remembers the screen


async def chat_stream(payload: dict) -> AsyncIterator[dict]:
    global used
    await ensure()
    used += 1
    if payload.get("model") in BATCH:
        payload = {**payload, "options": _batched(payload["model"], payload.get("options"))}
    async with httpx.AsyncClient(base_url=base(), timeout=httpx.Timeout(None, connect=10)) as c:
        async with c.stream("POST", "/api/chat", json={**payload, "stream": True}) as r:
            if r.status_code >= 400:
                body = (await r.aread()).decode(errors="replace")
                try:
                    body = json.loads(body).get("error", body)
                except Exception:
                    pass
                raise OllamaError(body)
            async for line in r.aiter_lines():
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if ev.get("error"):
                    raise OllamaError(ev["error"])
                yield ev


async def complete(model: str, messages: list[dict], options: dict | None = None, fmt=None, timeout: float = 180) -> str:
    """Non-streaming helper (titles, summaries)."""
    global used
    await ensure()
    used += 1
    async with httpx.AsyncClient(base_url=base(), timeout=httpx.Timeout(timeout, connect=10)) as c:
        body = {"model": model, "messages": messages, "stream": False, "options": _batched(model, options), "think": False}
        if fmt:
            body["format"] = fmt
        r = await c.post("/api/chat", json=body)
        if r.status_code >= 400 and "think" in r.text:
            body.pop("think", None)
            r = await c.post("/api/chat", json=body)
        r.raise_for_status()
        return (r.json().get("message") or {}).get("content", "")
