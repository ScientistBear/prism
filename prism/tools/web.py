"""Internet access: search and page reading."""

from __future__ import annotations

import asyncio
import re
from urllib.parse import urlparse

import httpx

from . import Ctx, Tool, ToolResult, obj

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"


async def _search(query: str, n: int, settings: dict, kind: str = "text") -> list[dict]:
    sx = (settings.get("searxng_url") or "").rstrip("/")
    if sx:
        try:
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.get(sx + "/search", params={"q": query, "format": "json", "categories": "news" if kind == "news" else "general"})
                r.raise_for_status()
                return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", ""), "date": x.get("publishedDate")}
                        for x in r.json().get("results", [])[:n]]
        except Exception:
            pass

    def run():
        from ddgs import DDGS
        with DDGS(timeout=15) as d:
            if kind == "news":
                res = d.news(query, max_results=n)
                return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("body", ""), "date": x.get("date"), "source": x.get("source")} for x in res]
            res = d.text(query, max_results=n)
            return [{"title": x.get("title", ""), "url": x.get("href", ""), "snippet": x.get("body", "")} for x in res]

    last = None
    for _ in range(2):
        try:
            return await asyncio.to_thread(run)
        except Exception as e:  # noqa: BLE001
            last = e
            await asyncio.sleep(1)
    raise RuntimeError(f"search failed: {last}")


async def web_search(args: dict, ctx: Ctx) -> ToolResult:
    q = (args.get("query") or "").strip()
    if not q:
        return ToolResult("No query given.", error=True)
    n = max(1, min(int(args.get("max_results") or 6), 12))
    kind = "news" if args.get("news") else "text"
    try:
        results = await _search(q, n, ctx.settings, kind)
    except Exception as e:  # noqa: BLE001
        return ToolResult(f"Search failed: {e}", error=True)
    if not results:
        return ToolResult(f"No results for '{q}'.", display={"kind": "search", "query": q, "results": []})
    lines = [f"Search results for '{q}':"]
    for i, r in enumerate(results, 1):
        date = f" ({r['date'][:10]})" if r.get("date") else ""
        lines.append(f"{i}. {r['title']}{date}\n   {r['url']}\n   {r['snippet']}")
    lines.append("\nOpen the most relevant pages with fetch_url for details before answering. Cite sources as links.")
    return ToolResult("\n".join(lines), display={"kind": "search", "query": q, "results": results})


def _extract(html: str, url: str) -> tuple[str, str]:
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html, flags=re.S | re.I)
    if m:
        title = re.sub(r"\s+", " ", m.group(1)).strip()
    try:
        import trafilatura
        text = trafilatura.extract(html, url=url, include_tables=True, include_links=False, favor_recall=True, output_format="markdown")
        if text and len(text) > 200:
            return title, text
    except Exception:
        pass
    text = re.sub(r"(?is)<(script|style|noscript|svg|header|footer|nav)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"(?s)<br\s*/?>|</p>|</div>|</li>|</h\d>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    import html as _h
    text = _h.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return title, text


async def fetch_url(args: dict, ctx: Ctx) -> ToolResult:
    url = (args.get("url") or "").strip()
    if not re.match(r"^https?://", url):
        url = "https://" + url
    host = urlparse(url).hostname or ""
    if host in ("localhost", "127.0.0.1", "0.0.0.0") or host.endswith(".local"):
        return ToolResult("Refusing to fetch local network addresses.", error=True)
    max_chars = max(1000, min(int(args.get("max_chars") or 12000), 40000))
    try:
        async with httpx.AsyncClient(timeout=25, follow_redirects=True, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}) as c:
            r = await c.get(url)
    except Exception as e:  # noqa: BLE001
        return ToolResult(f"Could not fetch {url}: {e}", error=True)
    ctype = r.headers.get("content-type", "")
    if r.status_code >= 400:
        return ToolResult(f"{url} returned HTTP {r.status_code}.", error=True)
    if "pdf" in ctype:
        return ToolResult(f"{url} is a PDF ({len(r.content)//1024} KB); PDF reading is not available. Try another source.", error=True)
    raw = r.text[:3_000_000]
    if "html" in ctype or raw.lstrip().startswith("<"):
        title, text = _extract(raw, str(r.url))
    else:
        title, text = "", raw
    total = len(text)
    if total > max_chars:
        text = text[:max_chars] + f"\n\n…(page truncated: showing {max_chars} of {total} characters)"
    head = f"# {title}\nURL: {r.url}\n\n" if title else f"URL: {r.url}\n\n"
    return ToolResult(head + text, display={"kind": "page", "url": str(r.url), "title": title or str(r.url), "chars": total})


TOOLS = [
    Tool(
        name="web_search",
        label="Searching the web",
        icon="search",
        description="Search the internet. Use for current events, facts you are unsure of, prices, documentation, anything after your training data. Returns titles, URLs and snippets.",
        parameters=obj({
            "query": {"type": "string", "description": "Search query, written like you would type it into a search engine."},
            "max_results": {"type": "integer", "description": "How many results (1-12, default 6)."},
            "news": {"type": "boolean", "description": "Search recent news articles instead of the general web."},
        }, ["query"]),
        run=web_search,
    ),
    Tool(
        name="fetch_url",
        label="Reading a page",
        icon="globe",
        description="Open a web page and return its main text as Markdown. Use after web_search to read sources, or when the user gives a link.",
        parameters=obj({
            "url": {"type": "string", "description": "The full URL to open."},
            "max_chars": {"type": "integer", "description": "Maximum characters to return (default 12000)."},
        }, ["url"]),
        run=fetch_url,
    ),
]
