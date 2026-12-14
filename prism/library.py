"""Where to find language models: the Ollama library and GGUF repos on Hugging Face."""

from __future__ import annotations

import html
import re
import time

import httpx

from . import config

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Prism/1.0"}
_cache: dict[str, tuple[float, object]] = {}

# Used when ollama.com can't be reached.
FALLBACK = [
    {"name": "qwen3", "description": "Qwen3 dense and MoE models with thinking and tool use.", "tags": ["tools", "thinking"], "sizes": ["0.6b", "1.7b", "4b", "8b", "14b", "30b", "32b"]},
    {"name": "gemma3", "description": "Google's Gemma 3, multimodal, 128K context.", "tags": ["vision"], "sizes": ["1b", "4b", "12b", "27b"]},
    {"name": "gpt-oss", "description": "OpenAI's open-weight reasoning models.", "tags": ["tools", "thinking"], "sizes": ["20b", "120b"]},
    {"name": "llama3.2", "description": "Meta's small Llama 3.2 models.", "tags": ["tools"], "sizes": ["1b", "3b"]},
    {"name": "qwen2.5-coder", "description": "Code-specialised Qwen 2.5.", "tags": ["tools"], "sizes": ["1.5b", "7b", "14b", "32b"]},
    {"name": "deepseek-r1", "description": "DeepSeek's open reasoning models.", "tags": ["tools", "thinking"], "sizes": ["1.5b", "7b", "8b", "14b", "32b"]},
    {"name": "mistral-small3.2", "description": "Mistral Small 3.2 with vision and tools.", "tags": ["tools", "vision"], "sizes": ["24b"]},
]


def _cached(key, ttl):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    return None


def _num(s: str) -> float:
    s = s.strip().upper().replace(",", "")
    mult = 1
    if s.endswith("K"):
        mult, s = 1e3, s[:-1]
    elif s.endswith("M"):
        mult, s = 1e6, s[:-1]
    elif s.endswith("B"):
        mult, s = 1e9, s[:-1]
    try:
        return float(s) * mult
    except ValueError:
        return 0


async def ollama_library(query: str = "") -> list[dict]:
    key = "lib:" + query
    hit = _cached(key, 3600)
    if hit is not None:
        return hit
    url = "https://ollama.com/library" if not query else f"https://ollama.com/search?q={httpx.QueryParams({'q': query})['q']}"
    try:
        async with httpx.AsyncClient(timeout=15, headers=UA, follow_redirects=True) as c:
            r = await c.get(url)
            r.raise_for_status()
            page = r.text
    except Exception:
        q = query.lower()
        return [m for m in FALLBACK if q in m["name"] or q in m["description"].lower()]
    items = []
    for block in re.findall(r'<li[^>]*>\s*<a href="/library/([^"]+)"(.*?)</li>', page, flags=re.S):
        name, body = block
        desc = re.search(r"<p[^>]*>(.*?)</p>", body, flags=re.S)
        spans = [html.unescape(re.sub(r"<[^>]+>", "", s)).strip() for s in re.findall(r"<span[^>]*>(.*?)</span>", body, flags=re.S)]
        caps = [s for s in spans if s in ("tools", "vision", "thinking", "embedding", "cloud", "audio")]
        # parameter sizes are lowercase ("8b", "1.5b", "135m", "e4b", "8x7b"); pull counts are uppercase ("121.1M")
        sizes = [s for s in spans if re.fullmatch(r"(e?\d+(\.\d+)?[bmk]|\d+x\d+(\.\d+)?b|a?\d+(\.\d+)?b-a\d+(\.\d+)?b)", s)]
        pulls = next((s for s in spans if re.fullmatch(r"[\d.,]+[KMB]?", s)), "")
        updated = next((s for s in spans if "ago" in s), "")
        items.append({
            "name": name,
            "description": html.unescape(re.sub(r"<[^>]+>", "", desc.group(1))).strip() if desc else "",
            "tags": caps,
            "sizes": sizes,
            "pulls": pulls,
            "pulls_n": _num(pulls) if pulls else 0,
            "updated": updated,
        })
    if not items:
        items = FALLBACK
    _cache[key] = (time.time(), items)
    return items


async def ollama_tags(name: str) -> list[dict]:
    """Available tags (variants) for a library model, with sizes."""
    key = "tags:" + name
    hit = _cached(key, 3600)
    if hit is not None:
        return hit
    try:
        async with httpx.AsyncClient(timeout=15, headers=UA, follow_redirects=True) as c:
            r = await c.get(f"https://ollama.com/library/{name}/tags")
            r.raise_for_status()
            page = r.text
    except Exception:
        return []
    tags = []
    seen = set()
    for m in re.finditer(r'href="/library/' + re.escape(name) + r':([^"]+)"', page):
        tag = m.group(1)
        if tag in seen:
            continue
        seen.add(tag)
        window = page[m.end(): m.end() + 1500]
        size = re.search(r"(\d+(?:\.\d+)?\s?[GMK]B)", window)
        ctx = re.search(r"(\d+K)\s*context", window)
        tags.append({"tag": tag, "size": size.group(1) if size else "", "context": ctx.group(1) if ctx else ""})
    _cache[key] = (time.time(), tags)
    return tags


def _hf_headers():
    h = dict(UA)
    tok = config.get("hf_token")
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


async def hf_search(query: str, limit: int = 30) -> list[dict]:
    key = f"hf:{query}:{limit}"
    hit = _cached(key, 600)
    if hit is not None:
        return hit
    params = {"filter": "gguf", "sort": "downloads", "direction": "-1", "limit": str(limit), "full": "false"}
    if query:
        params["search"] = query
    async with httpx.AsyncClient(timeout=20, headers=_hf_headers()) as c:
        r = await c.get("https://huggingface.co/api/models", params=params)
        r.raise_for_status()
        data = r.json()
    out = [{
        "id": m["id"],
        "downloads": m.get("downloads", 0),
        "likes": m.get("likes", 0),
        "updated": m.get("lastModified") or m.get("createdAt"),
        "pipeline": m.get("pipeline_tag"),
        "gated": bool(m.get("gated")),
    } for m in data]
    _cache[key] = (time.time(), out)
    return out


GGUF_RE = re.compile(r"\.gguf(\.part\d+of\d+)?$", re.I)
SPLIT_RE = re.compile(r"-\d{5}-of-\d{5}$")
QUANT_RE = re.compile(r"(IQ\d_[A-Z0-9_]+|Q\d_K(?:_[SMLX]+)?|Q\d_\d|Q\d_[A-Z0-9]+|BF16|F16|F32|MXFP4|NVFP4|UD-[A-Z0-9_]+)", re.I)


QUANT_ORDER = ["Q4_K_M", "UD-Q4_K_XL", "Q5_K_M", "UD-Q5_K_XL", "Q4_K_S", "IQ4_XS", "Q6_K", "UD-Q6_K_XL", "Q8_0",
               "Q3_K_M", "UD-Q3_K_XL", "Q5_K_S", "Q3_K_L", "Q2_K", "UD-Q2_K_XL"]


def group_quants(siblings: list[dict]) -> list[dict]:
    """Group a repo's GGUF files by quantisation, summing split parts.

    "name-Q4_K_M-00001-of-00003.gguf" and "name.Q4_K_M.gguf.part1of3" are parts of Q4_K_M, which
    is then marked ``split``: Ollama can't pull those from Hugging Face. "name-IQ4_XS-MTP.gguf" is
    its own variant. Vision projectors, imatrix files and speculative-decoding drafts are left out."""
    groups: dict[str, dict] = {}
    for s in siblings:
        fn = s.get("rfilename", "")
        low = fn.lower()
        if not GGUF_RE.search(low) or "mmproj" in low or "imatrix" in low:
            continue
        stem = SPLIT_RE.sub("", GGUF_RE.sub("", fn.split("/")[-1]))
        m = QUANT_RE.search(stem)
        q = (m.group(1) + stem[m.end():]).upper() if m else stem
        g = groups.setdefault(q, {"quant": q, "size": 0, "files": []})
        g["size"] += s.get("size") or (s.get("lfs") or {}).get("size") or 0
        g["files"].append(fn)
    groups = {k: g for k, g in groups.items() if "draft" not in k.lower()} or groups
    for g in groups.values():
        g["split"] = len(g["files"]) > 1
    return sorted(groups.values(), key=lambda g: (QUANT_ORDER.index(g["quant"]) if g["quant"] in QUANT_ORDER else 50, g["size"]))


async def hf_quants(repo: str) -> dict:
    """A repo's quantisations (see group_quants) and whether it's gated: gated repos need the
    user to accept their terms on Hugging Face first."""
    key = "hfq:" + repo
    hit = _cached(key, 600)
    if hit is not None:
        return hit
    async with httpx.AsyncClient(timeout=20, headers=_hf_headers()) as c:
        r = await c.get(f"https://huggingface.co/api/models/{repo}", params={"blobs": "true"})
        r.raise_for_status()
        info = r.json()
    out = {"quants": group_quants(info.get("siblings", [])), "gated": bool(info.get("gated"))}
    _cache[key] = (time.time(), out)
    return out
