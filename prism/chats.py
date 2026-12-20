"""Conversations on disk, and turning them into Ollama message lists."""

from __future__ import annotations

import base64
import json
import re
import threading
import time
import uuid
from pathlib import Path

from . import config

_lock = threading.Lock()


def _path(cid: str) -> Path:
    safe = "".join(ch for ch in cid if ch.isalnum() or ch in "-_")
    return config.CHATS_DIR / f"{safe}.json"


def new(mode: str = "chat", model: str = "", title: str = "", settings: dict | None = None, temporary: bool = False) -> dict:
    cid = uuid.uuid4().hex[:12]
    chat = {
        "id": cid, "mode": mode, "title": title or ("New project chat" if mode == "code" else "Temporary chat" if temporary else "New chat"),
        "model": model, "created": time.time(), "updated": time.time(), "pinned": False,
        "settings": settings or {}, "messages": [],
    }
    if temporary:
        chat["temporary"] = True  # not listed, uses no memories, deleted when you leave it
    save(chat)
    return chat


_deleted: set[str] = set()  # a reply still finishing must not write a deleted chat back


def save(chat: dict):
    if chat.get("id") in _deleted:
        return
    chat["updated"] = time.time()
    with _lock:
        p = _path(chat["id"])
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(chat), encoding="utf-8")
        tmp.replace(p)


def get(cid: str) -> dict | None:
    p = _path(cid)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def delete(cid: str) -> bool:
    _deleted.add(cid)
    p = _path(cid)
    if p.exists():
        p.unlink()
        return True
    return False


def purge_temporary(older_than: float = 0) -> int:
    """Delete temporary chats (the page deletes one when you leave it; this catches a closed tab)."""
    n = 0
    for p in config.CHATS_DIR.glob("*.json"):
        try:
            c = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if c.get("temporary") and time.time() - c.get("updated", 0) >= older_than:
            p.unlink(missing_ok=True)
            n += 1
    return n


def list_all() -> list[dict]:
    out = []
    for p in config.CHATS_DIR.glob("*.json"):
        try:
            c = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if c.get("temporary"):
            continue
        last = next((m for m in reversed(c.get("messages", [])) if m.get("role") in ("user", "assistant")), None)
        preview = ""
        if last:
            preview = last.get("content") or next((pt.get("text", "") for pt in last.get("parts", []) if pt.get("type") == "text"), "")
        out.append({
            "id": c["id"], "mode": c.get("mode", "chat"), "title": c.get("title", ""), "model": c.get("model", ""),
            "updated": c.get("updated", 0), "created": c.get("created", 0), "pinned": c.get("pinned", False),
            "count": len(c.get("messages", [])), "preview": (preview or "")[:140],
            "workspace": (c.get("settings") or {}).get("workspace"),
        })
    out.sort(key=lambda x: (not x["pinned"], -x["updated"]))
    return out


def text_of(msg: dict) -> str:
    if msg.get("role") == "user":
        return msg.get("content", "")
    return "".join(p.get("text", "") for p in msg.get("parts", []) if p.get("type") == "text")


def to_ollama(messages: list[dict], vision: bool, max_tool_chars: int = 6000, thinking: str | None = None) -> list[dict]:
    """UI messages -> Ollama chat history (assistant tool calls and tool results included).

    `thinking` hands the model back its own reasoning from the turn in progress (everything after
    the last user message), so a plan it made before a tool call isn't gone on the next round:
    "content" puts it in <think> tags at the start of the content, which is where GGUF chat
    templates look for it; "field" uses Ollama's `thinking` field, which Ollama's own templates
    read; None leaves it out. Reasoning from earlier turns is never sent.

    A "nudge" part (Prism telling the model to carry on) becomes a user message. A "compact" part
    marks where the context was compacted: everything before it is replaced by its summary.
    """
    out: list[dict] = []
    last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
    cut = last_compaction(messages)
    first = 0
    if cut:
        ci, cj = cut
        summary = messages[ci]["parts"][cj]["summary"]
        # the request being worked on when the summary was made, word for word
        asked = max((i for i in range(ci) if messages[i].get("role") == "user"), default=-1)
        request = messages[asked].get("content", "") if asked >= 0 else ""
        out.append({"role": "user", "content": summary_message(summary, request)})
        first = ci
    for idx in range(first, len(messages)):
        m = messages[idx]
        if m.get("role") == "user":
            content = m.get("content", "")
            for a in m.get("attachments", []):
                if a.get("kind") == "text" and a.get("text"):
                    content += f"\n\n<attached file name=\"{a.get('name')}\">\n{a['text']}\n</attached file>"
                elif a.get("kind") == "image":
                    content += f"\n\n[attached image id: {a.get('id')}]"
            msg = {"role": "user", "content": content}
            if vision:
                imgs = [a["b64"] for a in m.get("attachments", []) if a.get("kind") == "image" and a.get("b64")]
                if imgs:
                    msg["images"] = imgs
            out.append(msg)
        elif m.get("role") == "assistant":
            parts = m.get("parts", [])
            if cut and idx == cut[0]:
                parts = parts[cut[1] + 1:]
            out.extend(_assistant(parts, thinking if idx > last_user else None, max_tool_chars, vision and idx > last_user))
    return out


def _assistant(parts: list[dict], keep: str | None, max_tool_chars: int, see: bool = False) -> list[dict]:
    """One assistant message's parts -> assistant/tool/user messages, a round at a time."""
    out: list[dict] = []
    text, think, calls = "", "", []

    def flush():
        nonlocal text, think, calls
        msg = {"role": "assistant", "content": text}
        plan = _THINK_TAG.sub("", think).strip() if keep else ""
        if plan and keep == "content":
            msg["content"] = f"<think>\n{plan}\n</think>\n\n{text}"
        elif plan and keep == "field":
            msg["thinking"] = plan
        if calls:
            msg["tool_calls"] = [c["call"] for c in calls]
        if msg["content"] or calls or msg.get("thinking"):
            out.append(msg)
        out.extend(c["result"] for c in calls)
        text, think, calls = "", "", []

    for p in parts:
        kind = p.get("type")
        if kind in ("text", "thinking"):
            if calls:  # anything after tool results begins the next round
                flush()
            if kind == "text":
                text += p.get("text", "")
            else:
                think += p.get("text", "")
        elif kind == "nudge":
            flush()
            out.append({"role": "user", "content": p.get("text", "")})
        elif kind == "tool":
            result = p.get("result_text") or p.get("error") or "(no output)"
            if len(result) > max_tool_chars:
                result = result[:max_tool_chars] + "\n…(truncated)"
            res = {"role": "tool", "tool_name": p.get("name"), "content": result}
            if see and p.get("look"):  # screenshots from check_page: the model looks at them itself
                imgs = [base64.b64encode(Path(f).read_bytes()).decode() for f in p["look"][-2:] if Path(f).is_file()]
                if imgs:
                    res["images"] = imgs
            calls.append({"call": {"function": {"name": p.get("name"), "arguments": p.get("args") or {}}}, "result": res})
    flush()
    return out


# ---------------------------------------------------------------- keeping the context small

SUMMARY_HEAD = "[Prism compacted the earlier part of this conversation to fit the context window. Summary:]"


def summary_message(summary: str, request: str = "") -> str:
    text = f"{SUMMARY_HEAD}\n\n{summary.strip()}"
    if request.strip():
        text += f"\n\n---\nThe request being worked on, word for word:\n{request.strip()}"
    return text + "\n\nCarry on from where you left off."


def last_compaction(messages: list[dict]) -> tuple[int, int] | None:
    """(message index, part index) of the newest compaction, if the chat has one."""
    for i in range(len(messages) - 1, -1, -1):
        parts = messages[i].get("parts") or []
        for j in range(len(parts) - 1, -1, -1):
            if parts[j].get("type") == "compact" and parts[j].get("summary"):
                return i, j
    return None


def round_starts(parts: list[dict]) -> list[int]:
    """Where each model round begins in an assistant message's parts."""
    starts, after_tool = [0] if parts else [], False
    for i, p in enumerate(parts):
        if p.get("type") == "tool":
            after_tool = True
        elif after_tool:
            starts.append(i)
            after_tool = False
    return starts


_THINK_BLOCK = re.compile(r"<think>.*?</think>\s*", re.S)


def prune(msgs: list[dict], level: int = 1, keep_latest: bool = True) -> list[dict]:
    """Shrink the older part of the history the model sees. The saved chat is left as it is.

    Level 1 cuts long tool-call arguments (whole files being written; they're on disk and the
    model can read them again) and long tool results. Level 2 also drops earlier reasoning.
    The latest round, from the last assistant message on, is left whole unless keep_latest is off.
    """
    last = max((i for i, m in enumerate(msgs) if m.get("role") == "assistant"), default=len(msgs)) if keep_latest else len(msgs)
    out = []
    for i, m in enumerate(msgs):
        if i >= last or m.get("content", "").startswith(SUMMARY_HEAD):
            out.append(m)
            continue
        m = dict(m)
        if m.get("role") == "assistant":
            if m.get("tool_calls"):
                m["tool_calls"] = [_shrink_call(c) for c in m["tool_calls"]]
            if level >= 2:
                m.pop("thinking", None)
                m["content"] = _THINK_BLOCK.sub("", m.get("content") or "")
        elif m.get("role") == "tool":
            m["content"] = clip(m.get("content") or "", 1500)
        out.append(m)
    return out


def _shrink_call(call: dict) -> dict:
    fn = dict(call.get("function") or {})
    args = fn.get("arguments")
    if isinstance(args, dict):
        fn["arguments"] = {k: (f"[{len(v):,} characters, left out to save context]" if isinstance(v, str) and len(v) > 300 else v)
                           for k, v in args.items()}
    return {**call, "function": fn}


def clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head, tail = text[: limit * 2 // 3], text[-(limit // 3):]
    return f"{head}\n…[{len(text) - len(head) - len(tail):,} characters left out to save context; run the tool again if you need them]…\n{tail}"


def transcript(msgs: list[dict], per_message: int = 3000) -> str:
    """The model's view of a conversation as plain text, for summarising."""
    lines = []
    for m in msgs:
        role = m.get("role")
        if role == "tool":
            lines.append(f"[{m.get('tool_name', 'tool')} result]\n{clip(m.get('content') or '', per_message)}")
            continue
        content = _THINK_BLOCK.sub("", m.get("content") or "").strip()
        if role == "assistant":
            for c in m.get("tool_calls") or []:
                fn = c.get("function") or {}
                args = json.dumps(fn.get("arguments") or {}, ensure_ascii=False)
                content += f"\n[calls {fn.get('name')}({clip(args, 600)})]"
        if content.strip():
            lines.append(f"{(role or '').upper()}: {clip(content.strip(), per_message)}")
    return "\n\n".join(lines)


_THINK_TAG = re.compile(r"</?think>", re.I)


def estimate_tokens(messages: list[dict]) -> int:
    n = 0
    for m in messages:
        n += (len(m.get("content") or "") + len(m.get("thinking") or "")) // 3 + 6
        for tc in m.get("tool_calls") or []:
            n += len(json.dumps(tc)) // 3
        n += 768 * len(m.get("images") or [])
    return n


def fit_context(system: list[dict], history: list[dict], budget: int) -> tuple[list[dict], int]:
    """Drop the oldest turns until the conversation fits the context window."""
    msgs = list(history)
    if msgs and (msgs[0].get("content") or "").startswith(SUMMARY_HEAD):  # never drop the summary
        system, msgs = system + msgs[:1], msgs[1:]
    sys_tokens = estimate_tokens(system)
    dropped = 0
    while msgs and sys_tokens + estimate_tokens(msgs) > budget and len(msgs) > 1:
        # remove from the front, never leaving an orphan tool result first
        msgs.pop(0)
        dropped += 1
        while msgs and msgs[0].get("role") in ("tool", "assistant"):
            msgs.pop(0)
            dropped += 1
    return system + msgs, dropped
