"""The agent loop: stream from Ollama, call tools, repeat, and broadcast every step to the UI."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import chats, config, ollama, system
from .catalog import catalog
from .comfy import comfy
from .tools import Ctx, ToolResult, build_tools
from .tools.misc import load_memories

log = logging.getLogger("prism.agent")


class Run:
    def __init__(self, chat_id: str):
        self.id = uuid.uuid4().hex[:12]
        self.chat_id = chat_id
        self.events: list[dict] = []
        self.cond = asyncio.Condition()
        self.done = False
        self.task: asyncio.Task | None = None
        self.cancel = asyncio.Event()
        self.approvals: dict[str, asyncio.Future] = {}
        self.created = time.time()
        self.dropped_notice = False

    def emit(self, ev: dict):
        ev = {**ev, "seq": len(self.events), "run": self.id}
        self.events.append(ev)

        async def notify():
            async with self.cond:
                self.cond.notify_all()
        asyncio.ensure_future(notify())

    async def stream(self, start: int = 0):
        i = start
        while True:
            while i < len(self.events):
                yield self.events[i]
                i += 1
            if self.done:
                return
            async with self.cond:
                try:
                    await asyncio.wait_for(self.cond.wait(), 15)
                except asyncio.TimeoutError:
                    yield {"type": "ping"}


runs: dict[str, Run] = {}
active: dict[str, str] = {}  # chat id -> run id


def get_active(chat_id: str) -> Run | None:
    rid = active.get(chat_id)
    r = runs.get(rid) if rid else None
    return r if r and not r.done else None


# ---------------------------------------------------------------- prompts

CHAT_SYSTEM = """You are Prism, a capable, friendly AI assistant running entirely on the user's own computer.
Model: {model}. Current date and time: {now}.

Answer directly and well. Use Markdown: headings for long answers, lists, tables, and fenced code blocks with a language.

# Tools
You can call tools, and you should whenever they make the answer better:
- **web_search** and **fetch_url** give you the live internet. For anything time-sensitive (news, prices, versions, sports, weather, people, recent releases) or anything you are not sure of, search first, then open the 1-3 best pages with fetch_url and answer from them. Cite sources inline as Markdown links. Don't claim you can't browse.
- **generate_image**, **edit_image**, **generate_video** run the image and video models on this computer. When asked for a picture or clip, call the tool right away instead of describing what you would make. Expand the request into a rich prompt (subject, setting, composition, lighting, colour, style, lens; for video also the motion and camera move). Results appear in the chat automatically; afterwards, reply in a sentence or two. Don't paste file paths or links to them. To animate or edit a result, pass its ID (g_xxxx). **generate_3d** turns a picture into a textured 3D model (GLB): for a new object, make a clean picture first (one object, centred, plain background), then pass its ID. **generate_speech** speaks text aloud as an audio clip (narration, voice-overs, reading something out). **generate_sound** makes sound effects and music (not speech).
- **run_python** for maths, data analysis, conversions and charts. **calculator** for quick arithmetic.
- **save_memory** when the user tells you something worth remembering long-term.
Don't use tools for small talk or things you already know well. You may call several tools in a row.
{models}{memories}{custom}"""

CODE_SYSTEM = """You are Prism Code, an expert software engineer working inside the user's project on their own computer.
Model: {model}. Current date and time: {now}.
Project folder: {workspace}

You work agentically with tools: list_dir, read_file, search_files, edit_file, write_file, run_command, run_tests, check_page, run_python, web_search, fetch_url, generate_image.
How to work:
1. Explore first: list the project and read the relevant files before changing anything. Never guess file contents.
2. Make focused changes with edit_file (old_string copied exactly from read_file, without line numbers). Use write_file for new files.
3. Test your own work before you say it's done. Run run_tests after changes (write tests first if there are none). For anything with a
   web page (sites, apps, games), open it with check_page, click through what you built, and fix every console error, exception and
   failed request it reports. Look at its screenshot when you can see images. Don't stop at code you haven't run.
4. Use web_search/fetch_url for library docs and error messages you don't recognise.
5. Keep the user in the loop: a short plan before big changes, and a concise summary at the end of what changed and how you checked it.
Shell: {shell} on {platform}. `python`, `pytest` and `uv` are on PATH (use `uv venv` / `uv pip install` for project dependencies). Commands run in the project folder; quote carefully.
Follow the project's existing style. Don't create files that weren't needed. Don't run destructive commands (rm -rf, git reset --hard, force-push) unless asked.
{memories}{custom}{goal}"""

GOAL_NOTE = """
# Goal (set by the user with /goal)
{goal}
Keep working until all of it is done: plan the steps, do them one after another, and test as you go (run_tests, check_page).
You don't need to stop and ask between steps. When everything is done and verified, call finish_goal with a summary and the
evidence. If you truly can't continue without the user, call finish_goal with blocked=true and say what you need.
"""
GOAL_NUDGE = ("The goal isn't marked finished yet: {goal}\nCheck what's still missing, keep working on it, and verify it "
              "(run_tests, check_page). When it's fully done, call finish_goal with the evidence; if you're blocked, call it with blocked=true.")


def _models_note() -> str:
    ready_img = [e for e in catalog.list() if e.get("ready") and e.get("kind") == "image"]
    ready_vid = [e for e in catalog.list() if e.get("ready") and e.get("kind") == "video"]
    if not ready_img and not ready_vid:
        return "\nNo image or video models are installed yet. If the user wants one, the tools will tell you what to suggest.\n"
    parts = []
    if ready_img:
        parts.append("image: " + ", ".join(e["title"] for e in ready_img[:8]))
    if ready_vid:
        parts.append("video: " + ", ".join(e["title"] for e in ready_vid[:8]))
    return "\nInstalled media models — " + "; ".join(parts) + ".\n"


def _memories_note() -> str:
    mem = load_memories()
    if not mem:
        return ""
    return "\n# What you remember about the user\n" + "\n".join(f"- {m['text']}" for m in mem[-40:]) + "\n"


def system_prompt(chat: dict, model: str, s: dict, tools_on: bool) -> str:
    custom = (chat.get("settings", {}).get("system") or s.get("system_prompt") or "").strip()
    memories = _memories_note()
    if chat.get("temporary"):  # a temporary chat starts fresh and leaves nothing behind
        memories = "\n(This is a temporary chat: it isn't saved, and you don't remember anything about the user in it. Don't save memories.)\n"
    custom = f"\n# Instructions from the user\n{custom}\n" if custom else ""
    now = datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M %Z")
    g = chat.get("goal") or {}
    goal = GOAL_NOTE.format(goal=g["text"]) if g.get("status") == "active" and g.get("text") else ""
    if chat.get("mode") == "code":
        import platform
        text = CODE_SYSTEM.format(model=model, now=now, workspace=_workspace(chat, s), memories=memories, custom=custom,
                                  platform=system.os_name(), shell=system.shell()[1], goal=goal)
    else:
        text = CHAT_SYSTEM.format(model=model, now=now, models=_models_note() if tools_on else "", memories=memories, custom=custom) + goal
    if not tools_on:
        text = text.split("# Tools")[0] + "\n(Tools are switched off for this conversation or not supported by this model.)\n" + custom
    return text


def _workspace(chat: dict, s: dict) -> Path:
    w = (chat.get("settings") or {}).get("workspace") or s.get("workspace") or str(config.WORKSPACE_DIR)
    p = Path(w).expanduser()
    p.mkdir(parents=True, exist_ok=True)
    return p


# ---------------------------------------------------------------- run

async def start(chat_id: str, user_msg: dict | None) -> Run:
    if get_active(chat_id):
        raise RuntimeError("this chat is already generating")
    chat = chats.get(chat_id)
    if chat is None:
        raise KeyError(chat_id)
    run = Run(chat_id)
    runs[run.id] = run
    active[chat_id] = run.id
    if user_msg is not None:
        chat["messages"].append(user_msg)
        chats.save(chat)
    run.task = asyncio.create_task(_loop(run))
    # forget old finished runs
    for rid in [k for k, r in runs.items() if r.done and time.time() - r.created > 3600]:
        runs.pop(rid, None)
    return run


async def _loop(run: Run):
    chat = chats.get(run.chat_id)
    s = config.load()
    cs = chat.get("settings") or {}
    amsg = {"id": uuid.uuid4().hex[:10], "role": "assistant", "parts": [], "created": time.time(), "model": "", "stats": {}}
    num_ctx = 4096
    try:
        models = await ollama.list_models()
        model = chat.get("model") or s.get("default_model") or (models[0]["name"] if models else "")
        if not model:
            raise RuntimeError("No language model is installed. Open Models and download one.")
        if model not in {m["name"] for m in models}:
            raise RuntimeError(f"The model '{model}' isn't installed. Pick another one or download it from Models.")
        amsg["model"] = model
        chat["messages"].append(amsg)
        chats.save(chat)
        run.emit({"type": "start", "message": amsg})

        info = await ollama.show(model)

        async def reclaim_vram(check_comfy: bool):
            """Give the card back to the language model after (or before) image/video work."""
            if not s.get("smart_vram"):
                return
            if comfy.models_loaded or (check_comfy and await comfy.vram_held() > 512 * 1024 * 1024):
                await comfy.free(force=True)
                # a model that loaded while ComfyUI held the card sits partly on the CPU: reload it on the GPU
                for m in await ollama.running():
                    if m.get("size") and m.get("vram", 0) < m["size"] * 0.95:
                        await ollama.unload(m["name"])

        from . import sfx, tts
        tts.release_for_other_work()  # speech gives the card back while idle
        sfx.release_for_other_work()  # and so does the sound-effect engine
        await reclaim_vram(True)
        if comfy.cached_object_info():
            catalog.build(comfy.cached_object_info())

        num_ctx = chat_num_ctx(cs, s, info)
        tools_on = bool(info.get("tools")) and cs.get("tools_enabled", True) is not False
        goal_on = (chat.get("goal") or {}).get("status") == "active"
        tools = build_tools(chat.get("mode", "chat"), s, cs.get("tool_groups"), goal=goal_on) if tools_on else []
        tool_map = {t.name: t for t in tools}
        think = cs.get("think", s.get("think", True))
        sys_msg = [{"role": "system", "content": system_prompt(chat, model, s, tools_on)}]
        max_rounds = int(s.get("code_max_tool_rounds" if chat.get("mode") == "code" else "max_tool_rounds") or 16)
        if goal_on:  # a goal is bigger than one request: room for many rounds, and a push when it stops short
            max_rounds = max(max_rounds, int(s.get("goal_max_tool_rounds") or 80))
        goal_pushes = 0
        options = {
            "num_ctx": num_ctx,
            "temperature": float(cs.get("temperature", s.get("temperature", 0.7))),
            "top_p": float(cs.get("top_p", s.get("top_p", 0.95))),
        }
        workspace = _workspace(chat, s)
        sandbox = config.SANDBOX_DIR / chat["id"]

        async def approve(tool: str, args: dict) -> bool:
            key = {"run_command": "shell_approval", "run_python": "python_approval"}.get(tool)
            mode = s.get(key, "auto") if key else "auto"
            if mode != "ask" or (chat.get("settings") or {}).get("auto_approve"):
                return True
            aid = uuid.uuid4().hex[:8]
            fut = asyncio.get_running_loop().create_future()
            run.approvals[aid] = fut
            run.emit({"type": "approval", "id": aid, "tool": tool, "args": args})
            try:
                decision = await fut
            finally:
                run.approvals.pop(aid, None)
            if decision == "always":
                c2 = chats.get(chat["id"]) or chat
                c2.setdefault("settings", {})["auto_approve"] = True
                chat.setdefault("settings", {})["auto_approve"] = True
                chats.save(c2) if c2 is not chat else None
                return True
            return decision == "allow"

        def notice(text: str):
            amsg.setdefault("notices", []).append(text)
            run.emit({"type": "notice", "text": text})

        schemas = [t.schema() for t in tools]
        vision, tool_chars = bool(info.get("vision")), max(2000, num_ctx)
        budget = context_budget(num_ctx, schemas)
        auto_compact = s.get("auto_compact", True) is not False

        def view(level: int) -> list[dict]:
            # the model's reasoning from this turn is kept, so it remembers its plan between rounds
            msgs = chats.to_ollama(_with_images(chat["messages"], vision), vision, max_tool_chars=tool_chars,
                                   thinking=info.get("think_history"))
            return chats.prune(msgs, level) if level else msgs

        async def context() -> list[dict]:
            """The conversation as the model will see it this round, made to fit the window:
            first trim old tool output, then old reasoning, then compact, then drop the oldest."""
            for level in (0, 1, 2):
                msgs = view(level)
                if chats.estimate_tokens(sys_msg + msgs) <= budget:
                    return sys_msg + msgs
            if auto_compact and await compact(chat, amsg, model, num_ctx, run=run, budget=budget):
                for level in (0, 1, 2):
                    msgs = view(level)
                    if chats.estimate_tokens(sys_msg + msgs) <= budget:
                        return sys_msg + msgs
            fitted, dropped = chats.fit_context(sys_msg, msgs, budget)
            if dropped and not run.dropped_notice:
                run.dropped_notice = True
                notice(f"Older messages were left out to fit the {num_ctx:,}-token context window.")
            return fitted

        nudges = overflows = 0
        for round_no in range(max_rounds):
            if run.cancel.is_set():
                break
            if round_no:
                await reclaim_vram(False)
            ol_msgs = await context()
            if run.cancel.is_set():
                break
            payload = {"model": model, "messages": ol_msgs, "options": options, "keep_alive": s.get("keep_alive", "15m")}
            if tools:
                payload["tools"] = schemas
            if info.get("thinking"):
                payload["think"] = ollama.think_value(info, bool(think), cs.get("think_effort") or s.get("think_effort"))

            calls = []
            round_start = len(amsg["parts"])
            done_reason = ""
            t_start = time.time()
            first_token = None
            async for ev in ollama.chat_stream(payload):
                if run.cancel.is_set():
                    break
                m = ev.get("message") or {}
                if m.get("thinking"):
                    first_token = first_token or time.time()
                    _append(amsg, "thinking", m["thinking"])
                    run.emit({"type": "thinking", "text": m["thinking"]})
                if m.get("content"):
                    first_token = first_token or time.time()
                    _append(amsg, "text", m["content"])
                    run.emit({"type": "text", "text": m["content"]})
                if m.get("tool_calls"):
                    calls.extend(m["tool_calls"])
                if ev.get("done"):
                    done_reason = ev.get("done_reason") or ""
                    ev_ns = ev.get("eval_duration") or 0
                    stats = {
                        "prompt_tokens": ev.get("prompt_eval_count", 0),
                        "output_tokens": ev.get("eval_count", 0),
                        "tps": round(ev.get("eval_count", 0) / (ev_ns / 1e9), 1) if ev_ns else None,
                        "ttft": round((first_token or time.time()) - t_start, 2),
                        "load": round((ev.get("load_duration") or 0) / 1e9, 2),
                        "num_ctx": num_ctx,
                        "context_used": (ev.get("prompt_eval_count", 0) or 0) + (ev.get("eval_count", 0) or 0),
                    }
                    amsg["stats"] = stats
                    run.emit({"type": "stats", "stats": stats})
            # some models leak a stray character or two right before a tool call; drop it
            if calls and amsg["parts"] and amsg["parts"][-1].get("type") == "text" and len(amsg["parts"][-1]["text"].strip()) <= 2:
                amsg["parts"].pop()
                run.emit({"type": "drop_text"})
            # close the open thinking/text parts
            for p in amsg["parts"]:
                p.pop("open", None)
            chats.save(_merge(chat, amsg))
            if run.cancel.is_set():
                break
            if not calls:
                if done_reason == "length":
                    st = amsg["stats"]
                    full = st.get("context_used", 0) >= num_ctx * 0.9
                    # The window filled up mid-reply. If the history is what filled it, compact
                    # everything (the cut-off round included) and let the model pick up from there.
                    if full and auto_compact and overflows < 2 and st.get("prompt_tokens", 0) > num_ctx * 0.35:
                        overflows += 1
                        log.info("reply filled the context window; compacting and retrying (%d)", overflows)
                        if await compact(chat, amsg, model, num_ctx, run=run, budget=budget, keep_last_round=False):
                            continue
                    notice(f"The reply was cut off: it filled the {num_ctx:,}-token context window. Raise the context window in Settings and try again."
                           if full else "The reply was cut off at the model's maximum reply length.")
                    break
                # The model said what it would do next ("Writing it out now:") and then ended its
                # turn without calling a tool. Tell it to carry on, a couple of times at most.
                goal = chat.get("goal") or {}
                if goal_on and goal.get("status") == "active" and goal_pushes < int(s.get("goal_max_continues") or 8):
                    goal_pushes += 1
                    log.info("goal not finished; pushing the agent on (%d)", goal_pushes)
                    part = {"type": "nudge", "text": GOAL_NUDGE.format(goal=goal.get("text", ""))}
                    amsg["parts"].append(part)
                    run.emit({"type": "nudge", "part": part})
                    chats.save(_merge(chat, amsg))
                    continue
                if tools and nudges < 2 and stalled(amsg["parts"][round_start:]):
                    nudges += 1
                    log.info("model stopped mid-task; nudging it to continue (%d)", nudges)
                    part = {"type": "nudge", "text": NUDGE}
                    amsg["parts"].append(part)
                    run.emit({"type": "nudge", "part": part})
                    chats.save(_merge(chat, amsg))
                    continue
                break

            for call in calls:
                if run.cancel.is_set():
                    break
                fn = call.get("function") or {}
                name = fn.get("name", "")
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {"input": args}
                tool = tool_map.get(name)
                part = {"type": "tool", "id": uuid.uuid4().hex[:8], "name": name, "args": args, "status": "running",
                        "label": tool.label if tool else name, "icon": tool.icon if tool else "tool", "started": time.time()}
                amsg["parts"].append(part)
                run.emit({"type": "tool_start", "part": part})
                ctx = Ctx(chat=chat, mode=chat.get("mode", "chat"), workspace=workspace, sandbox=sandbox, settings=s,
                          emit=run.emit, cancel=run.cancel, approve=approve, part_id=part["id"])
                try:
                    if tool is None:
                        res = ToolResult(f"Unknown tool '{name}'. Available: {', '.join(tool_map)}", error=True)
                    else:
                        res = await tool.run(args, ctx)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    log.exception("tool %s failed", name)
                    res = ToolResult(f"Tool error: {e}", error=True)
                part.update({
                    "status": "error" if res.error else "done",
                    "result_text": res.text,
                    "media": res.media,
                    "display": res.display,
                    **({"look": res.look} if res.look else {}),
                    "seconds": round(time.time() - part["started"], 1),
                })
                run.emit({"type": "tool_end", "part": part})
                chats.save(_merge(chat, amsg))
                if res.media and s.get("smart_vram"):
                    pass  # the LLM reloads itself on the next request
        else:
            notice(f"Stopped after {max_rounds} tool rounds.")
        if run.cancel.is_set():
            amsg["stopped"] = True
    except asyncio.CancelledError:
        amsg["stopped"] = True
    except Exception as e:  # noqa: BLE001
        log.exception("chat run failed")
        amsg["error"] = str(e) or e.__class__.__name__
        run.emit({"type": "error", "text": amsg["error"]})
        if amsg not in chat["messages"]:
            chat["messages"].append(amsg)
    finally:
        for p in amsg["parts"]:
            p.pop("open", None)
            if p.get("type") == "tool" and p.get("status") == "running":
                p["status"] = "error"
                p["result_text"] = "stopped"
        try:
            chats.save(_merge(chat, amsg))
        except Exception:
            log.exception("could not save chat")
        run.emit({"type": "done", "message": amsg})
        run.done = True
        active.pop(run.chat_id, None)
        async with run.cond:
            run.cond.notify_all()
    # name new chats from their first exchange
    try:
        if chat and chat.get("title") in ("New chat", "New project chat") and amsg.get("model") and not amsg.get("error"):
            await _auto_title(chat["id"], amsg["model"], num_ctx)
    except Exception:
        log.exception("title failed")


NUDGE = ("You ended your turn after saying what you'd do next, but you didn't call a tool, so nothing happened. "
         "Carry on now: call the tools to do it. If the task really is finished, reply with a short summary instead.")

# "let me write…", "I'll now create…", "now let me…", "writing it out now" — but not "let me know"
_PROMISE = re.compile(
    r"\blet me\b(?! know)"
    r"|\blet'?s (now )?(start|begin|write|create|build|make|run|implement|set up|add|check|look)\b"
    r"|\b(i'll|i will|i'm going to|i am going to|i'm about to)\s+(now\s+|go ahead and\s+)?"
    r"(start|begin|write|create|build|implement|make|add|run|set up|generate|search|check|look|fetch|install|fix|update|edit|code|put|draft)\b"
    r"|\b(now|next),? (i'll|i will|let me)\b"
    r"|\b(writing|creating|building|implementing|generating)\b.{0,40}\bnow\b",
    re.I)
# offers and questions to the user are a fine place to stop
_OFFER = re.compile(r"\?|let me know|if you('d| would)? (like|want|prefer)|if you want|feel free|happy to|would you", re.I)


def stalled(parts: list[dict]) -> bool:
    """Did this round end with no reply, or with the model announcing work it then didn't do?"""
    text = "".join(p.get("text", "") for p in parts if p.get("type") == "text").replace("’", "'")
    text = text.rstrip("*_~ \t\n")  # bold/italic markers, but not a closing code fence
    if not text:
        return True
    last = text.splitlines()[-1].strip()
    if last.endswith((":", "…", "...")):
        return True
    if _OFFER.search(last):
        return False
    return bool(_PROMISE.search(last))


# ---------------------------------------------------------------- context window

def chat_num_ctx(cs: dict, s: dict, info: dict) -> int:
    num_ctx = int(cs.get("num_ctx") or s.get("num_ctx") or 8192)
    if info.get("context_max"):
        num_ctx = min(num_ctx, int(info["context_max"]))
    return num_ctx


def context_budget(num_ctx: int, schemas: list[dict]) -> int:
    """Tokens the system prompt and conversation may use: the tool definitions take their share,
    and the rest is left for the reply, which can be a whole file plus the thinking before it."""
    reply = max(2048, int(num_ctx * 0.3))
    return num_ctx - reply - len(json.dumps(schemas)) // 3


COMPACT_SYSTEM = """You compact the working memory of an AI assistant. Its earlier messages are about to be removed to make room, and your summary is all it will have of them, so it must be able to carry on the task without asking the user anything.

Be specific: exact file paths, function and variable names, commands, numbers, URLs and error messages. Use these sections:
## Goal
What the user asked for, with every requirement and preference they gave (quote short instructions word for word).
## Done so far
Files created or changed (path: what is in it now), commands run and what they showed, things looked up.
## Current state
What works, what is broken or unfinished, the latest errors.
## Key details
Design decisions, structure, names and values needed to continue.
## Next steps
The immediate next action first.

Keep it under about 700 words. Only include what is in the transcript."""


async def _until_cancelled(coro, cancel: asyncio.Event | None):
    """Await coro, giving up (None) if the run is stopped meanwhile."""
    task = asyncio.ensure_future(coro)
    if cancel is None:
        return await task
    waiter = asyncio.ensure_future(cancel.wait())
    done, _ = await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
    waiter.cancel()
    if task in done:
        return task.result()
    task.cancel()
    return None


async def compact(chat: dict, amsg: dict, model: str, num_ctx: int, run: Run | None = None,
                  budget: int | None = None, keep_last_round: bool = True) -> dict | None:
    """Summarise the conversation so far with the model and mark the spot with a "compact" part.

    From then on the model sees the summary instead of everything before that spot. The latest
    round of `amsg` stays as it was when it isn't too big. The saved chat keeps every message.
    """
    budget = budget or context_budget(num_ctx, [])
    parts = amsg["parts"]
    cut = len(parts)
    if keep_last_round:
        starts = chats.round_starts(parts)
        if starts and starts[-1] < len(parts):
            kept = chats._assistant(parts[starts[-1]:], None, max(2000, num_ctx))
            if chats.estimate_tokens(kept) < budget * 0.4:
                cut = starts[-1]
    ai = next((i for i, m in enumerate(chat["messages"]) if m.get("id") == amsg.get("id")), None)
    if ai is None:
        return None
    full = chats.to_ollama(chat["messages"], False, max_tool_chars=max(2000, num_ctx))
    before = chat["messages"][:ai] + [{**amsg, "parts": parts[:cut]}]
    text = chats.transcript(chats.to_ollama(before, False, max_tool_chars=4000))
    if not text.strip():
        return None
    room = max(2000, (num_ctx - 2500) * 3)  # characters of transcript that fit with the prompt and summary
    if len(text) > room:  # keep the start (goal, earlier summary) and as much of the recent end as fits
        head = room // 4
        text = text[:head] + "\n\n…[middle of the conversation left out]…\n\n" + text[-(room - head):]

    if run:
        run.emit({"type": "compact", "index": cut, "part": {"type": "compact", "pending": True}})
    log.info("compacting chat %s (%d messages, %d chars)", chat["id"], len(before), len(text))
    try:
        raw = await _until_cancelled(ollama.complete(model, [
            {"role": "system", "content": COMPACT_SYSTEM},
            {"role": "user", "content": f"Transcript to summarise:\n\n{text}"},
        ], {"num_ctx": num_ctx, "temperature": 0.2, "num_predict": 1500}, timeout=900), run.cancel if run else None)
    except Exception:
        log.exception("compaction failed")
        raw = None
    summary = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S).strip()
    if not summary:
        if run:
            run.emit({"type": "compact", "index": cut, "part": None})
        return None
    part = {"type": "compact", "summary": summary, "created": time.time(), "auto": run is not None,
            "before": chats.estimate_tokens(full)}
    parts.insert(cut, part)
    part["after"] = chats.estimate_tokens(chats.to_ollama(chat["messages"], False, max_tool_chars=max(2000, num_ctx)))
    chats.save(_merge(chat, amsg))
    if run:
        run.emit({"type": "compact", "index": cut, "part": part})
    log.info("compacted chat %s: ~%d -> ~%d tokens", chat["id"], part["before"], part["after"])
    return part


async def compact_now(chat_id: str) -> dict:
    """Compact a chat on request (the Compact button), summarising everything so far."""
    if get_active(chat_id):
        raise RuntimeError("Wait for the reply to finish first.")
    chat = chats.get(chat_id)
    if chat is None:
        raise KeyError(chat_id)
    amsg = next((m for m in reversed(chat["messages"]) if m.get("role") == "assistant"), None)
    if amsg is None:
        raise ValueError("There's nothing to compact yet.")
    s = config.load()
    model = amsg.get("model") or chat.get("model") or s.get("default_model")
    info = await ollama.show(model)
    part = await compact(chat, amsg, model, chat_num_ctx(chat.get("settings") or {}, s, info), keep_last_round=False)
    if part is None:
        raise RuntimeError("The model didn't return a summary.")
    return part


def _merge(chat: dict, amsg: dict) -> dict:
    """Re-read the chat (the UI may have renamed it) and put our assistant message in."""
    fresh = chats.get(chat["id"]) or chat
    msgs = fresh.get("messages", [])
    for i, m in enumerate(msgs):
        if m.get("id") == amsg["id"]:
            msgs[i] = amsg
            break
    else:
        msgs.append(amsg)
    chat["messages"] = msgs
    chat["title"] = fresh.get("title", chat.get("title"))
    chat["settings"] = {**fresh.get("settings", {}), **{k: v for k, v in chat.get("settings", {}).items() if k == "auto_approve"}}
    return chat


def _append(amsg: dict, kind: str, text: str):
    parts = amsg["parts"]
    if parts and parts[-1].get("type") == kind and parts[-1].get("open"):
        parts[-1]["text"] += text
    else:
        for p in parts:
            p.pop("open", None)
        parts.append({"type": kind, "text": text, "open": True})


def _with_images(messages: list[dict], vision: bool) -> list[dict]:
    if not vision:
        return messages
    out = []
    user_idx = [i for i, m in enumerate(messages) if m.get("role") == "user"]
    recent = set(user_idx[-3:])
    for i, m in enumerate(messages):
        if i in recent and any(a.get("kind") == "image" for a in m.get("attachments", [])):
            m = json.loads(json.dumps(m))
            for a in m.get("attachments", []):
                if a.get("kind") == "image":
                    p = config.UPLOADS_DIR / a.get("file", "")
                    if p.is_file():
                        a["b64"] = base64.b64encode(p.read_bytes()).decode()
        out.append(m)
    return out


async def _auto_title(chat_id: str, model: str, num_ctx: int = 4096):
    chat = chats.get(chat_id)
    if not chat:
        return
    first_user = next((m for m in chat["messages"] if m.get("role") == "user"), None)
    first_ai = next((m for m in chat["messages"] if m.get("role") == "assistant"), None)
    if not first_user:
        return
    convo = f"User: {first_user.get('content', '')[:1200]}\nAssistant: {chats.text_of(first_ai or {})[:600]}"
    try:
        raw = await asyncio.wait_for(ollama.complete(model, [
            {"role": "system", "content": "You write very short titles for conversations: 2-6 words naming the topic, no quotes, no trailing punctuation. Answer in JSON."},
            {"role": "user", "content": convo},
        # same context size as the chat: a different one makes Ollama reload the whole model
        ], {"num_ctx": num_ctx, "temperature": 0.3, "num_predict": 60},
            fmt={"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]}), 60)
        try:
            title = json.loads(raw).get("title", "")
        except Exception:
            title = raw
    except Exception:
        title = ""
    title = re.sub(r"<think>.*?</think>", "", title or "", flags=re.S)
    title = re.sub(r"</?think>", "", title).strip()
    title = next((ln.strip() for ln in title.splitlines() if ln.strip()), "")
    title = title.strip('"').strip("'").strip("*#").strip()[:60]
    if not title or len(title.split()) > 12:
        words = (first_user.get("content", "") or "New chat").split()
        title = " ".join(words[:7]) + ("…" if len(words) > 7 else "")
    chat = chats.get(chat_id)
    if chat and chat.get("title") in ("New chat", "New project chat"):
        chat["title"] = title
        chats.save(chat)
        r = runs.get(next((rid for rid, rr in runs.items() if rr.chat_id == chat_id), ""), None)
        if r:
            r.events.append({"type": "title", "title": title, "seq": len(r.events)})


def stop(chat_id: str) -> bool:
    r = get_active(chat_id)
    if not r:
        return False
    r.cancel.set()
    for f in r.approvals.values():
        if not f.done():
            f.set_result("deny")
    return True


def answer_approval(run_id: str, aid: str, decision: str) -> bool:
    r = runs.get(run_id)
    if not r:
        return False
    f = r.approvals.get(aid)
    if not f or f.done():
        return False
    f.set_result(decision)
    return True
