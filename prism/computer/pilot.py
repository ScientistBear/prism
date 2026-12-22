"""The Computer page's pilot: Freefall (vendor/freefall) using the screen Prism gives it.

Freefall plans, reads its model's command lines as they're written, checks each for safety and does
simple requests without the model. This is its client: it sends the screen, does each line it's told to
(click, type, press, open...) and answers with how it went, shows its questions and drawings, and stops it
when you take the mouse. Everything that happens goes into a log the Computer page and the bar follow.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import re
import struct
import time
import uuid

from .. import config, ollama, system
from . import PAINT, Screen, ScreenError, bar_url, distance, get, paint_url, resize_jpeg, speak
from .engine import ModelDoor, engine
from .video import SIDES, SMALL, can_watch, square

from freefall.commands import Command, parse_line  # noqa: E402
from freefall.instant import is_browser  # noqa: E402

log = logging.getLogger("prism.computer")

# how the pointer glides (seconds across the screen) and how fast it types (letters a second; 0 = at once)
SPEEDS = {"deliberate": (1.0, 14), "balanced": (0.5, 40), "fast": (0.2, 0), "instant": (0.0, 0)}
SPEEDS.update(slow=SPEEDS["deliberate"], normal=SPEEDS["balanced"])  # the names it had before
DETAIL = {"fast": 1280, "sharp": 1600}
BATCH = 1312     # how much the model reads at once: a whole frame of video (1296; Ollama's own 512 takes three goes)
ATTEND = 40      # seconds it keeps an eye on the screen after you talk, open the bar or finish a task
GLANCE = 0.8     # seconds between frames of its video while things move
TYPE_LIMIT = 18  # seconds: Freefall waits 30 for a line, so long text goes in faster

# what you say while it works
STOP = {"stop", "stop it", "stop now", "stop that", "cancel", "abort", "never mind", "nevermind", "forget it", "quit"}
PAUSE = {"wait", "pause", "hold on", "hang on", "one moment", "one second"}
RESUME = {"resume", "continue", "carry on", "go on", "keep going", "go ahead"}
YES = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "do it", "go ahead", "yes please", "please do", "confirm", "allow"}
# said mid-task, these change what it's doing: it stops and starts again with them (anything else is added on)
CHANGE = re.compile(r"^(no|nope|not|wait|actually|sorry|wrong|don't|dont|do not)\b|\binstead\b")
NO = {"no", "nope", "no thanks", "don't", "do not", "dont", "deny", "don't do it"}

KEYS = {"cmd": "super", "control": "ctrl", "option": "alt", "return": "enter", "escape": "esc", "delete": "backspace",
        "forwarddelete": "delete"}  # Freefall's key names -> Prism's
COLORS = ("white", "red", "yellow", "green", "blue", "orange", "purple", "pink", "black", "gray")
HEADER = struct.Struct(">BdI")  # a screen frame's header: kind, time, number


def plain(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s']", " ", (text or "").lower().replace("’", "'"))).strip().removeprefix("please ").removesuffix(" please")


def key_name(k: str) -> str:
    k = k.removeprefix("right") if k.startswith("right") and k != "right" else k
    return KEYS.get(k, k)


def browser_name(window: dict) -> str | None:
    """The window's app, by a name Freefall knows, if it's a web browser (org.mozilla.firefox: "firefox")."""
    app = str(window.get("app") or "")
    tail = re.split(r" [-–—] ", str(window.get("title") or ""))[-1]  # Windows only gives the title
    return next((n for n in (app, app.split(".")[-1], app.replace("-", " "), app.split("-")[0], tail) if is_browser(n)), None)


def platform_name(kind: str) -> str:
    return "windows" if system.WINDOWS and kind != "practice" else "linux"


def instructions(kind: str) -> str:
    """What Freefall will tell the model first (the same words it sends), to read ahead before the first task."""
    from freefall.brain.prompt import system_prompt
    return system_prompt("norm1000", platform=platform_name(kind), app_client=True, draw=True, draw_visible=True)


def describe(cmd: Command) -> tuple[str, str]:
    """A line as (what kind of action, what to show for it)."""
    a, v = cmd.args, cmd.verb
    if v in ("click", "double"):
        n = 2 if v == "double" else int(a.get("count") or 1)
        how = "Double-click" if n == 2 else "Triple-click" if n > 2 else "Right-click" if a.get("button") == "right" else "Click"
        return "click", f"{how} {a.get('target') or 'here'}"
    if v == "type":
        t = a["text"]
        return "type_text", f"Type “{t[:80]}{'…' if len(t) > 80 else ''}”"
    if v == "press":
        return "press_keys", "Press " + "+".join(key_name(k) for k in a["keys"])
    if v in ("hold", "release"):
        what = "the mouse button" if a["key"] == "mouse" else "everything" if a["key"] == "all" else key_name(a["key"])
        return "press_keys", f"{'Hold' if v == 'hold' else 'Let go of'} {what}"
    if v == "scroll":
        dx, dy = a["dx"], a["dy"]
        return "scroll", "Scroll " + (("down" if dy > 0 else "up") if abs(dy) >= abs(dx) else ("right" if dx > 0 else "left"))
    if v == "open":
        return "open_app", f"Open {a['text']}"
    return {"move": ("move", "Move the pointer"), "drag": ("drag", "Drag"), "wait": ("wait", f"Wait {a.get('ms', 0) / 1000:g} s"),
            "inspect": ("move", "Look closer"), "copy": ("press_keys", "Copy a picture")}.get(v, ("draw", v.capitalize()))


async def _card_free() -> int | None:
    """Free bytes on the graphics card, as ComfyUI sees it."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=3) as c:
            r = await c.get(config.get("comfy_url").rstrip("/") + "/system_stats")
            return int(sum(d.get("vram_free", 0) for d in r.json().get("devices") or []))
    except Exception:  # noqa: BLE001
        return None


_background: set = set()


def _notches(d: int) -> int:
    """Pixels to turns of the mouse wheel (about 100 each)."""
    return 0 if not d else max(1, min(30, round(abs(d) / 100))) * (1 if d > 0 else -1)


def _look(jpeg: bytes, side: int, last: tuple, cursor=None, width: int = 1280, bar: bool = False, even: bool = False):
    """The picture at the model's size, the part that changed since `last` ([x, y, w, h]; None: nothing but the
    mouse pointer), and where the pointer is in it ([x, y, size]); `cursor` is 0-1 across the screen. With the
    Computer bar on it (`bar`), what changes there (its orb turns, its words follow yours) isn't the screen changing."""
    from PIL import Image, ImageChops
    height = width * (lambda wh: wh[1] / wh[0])(Image.open(io.BytesIO(jpeg)).size)
    # `even`: stretched to a square, for video and for screens much wider than usual
    small, size = square(jpeg, side) if even else resize_jpeg(jpeg, side)
    kx, ky = size[0] / width, size[1] / height
    gray = Image.open(io.BytesIO(small)).convert("L").reduce(4)
    spot = [int(cursor[0] * size[0]), int(cursor[1] * size[1]), max(12, round(24 * max(1, width / 1600) * max(kx, ky)))] if cursor else None
    if not last or last[2] != size:
        return small, size, gray, [0, 0, *size], spot
    diff = ImageChops.difference(gray, last[1]).point(lambda v: 255 if v > 14 else 0)
    for p in (spot, last[3]):
        if p:
            x, y, s = p
            diff.paste(0, ((x - s // 2) // 4, (y - s // 2) // 4, (x + s) // 4 + 1, (y + s) // 4 + 1))
    if bar:  # at the top in the middle, at most 460 x 90 or so (web/overlay.html)
        half, k = size[0] / 2, max(1, width / 1920)
        diff.paste(0, (int(half - 250 * k * kx) // 4, 0, int(half + 250 * k * kx) // 4 + 1, int(96 * k * ky) // 4 + 1))
    box = diff.getbbox()
    if box is None:
        return small, size, gray, None, spot
    x, y = box[0] * 4, box[1] * 4
    return small, size, gray, [x, y, min(box[2] * 4, size[0]) - x, min(box[3] * 4, size[1]) - y], spot


class Pilot:
    def __init__(self):
        from ..agent import Run
        self._Run = Run
        self.log = Run("computer")
        self.kind = "desktop"
        self.state = "idle"       # idle | starting | running | paused | asking
        self.task: asyncio.Task | None = None
        self.cancel = asyncio.Event()
        self.resume = asyncio.Event()
        self.pause_reason = ""
        self.inbox: list[str] = []
        self.pending: dict[str, str] = {}  # questions waiting for your yes or no: id -> its mark on the screen
        self.current = ""
        self.model = ""
        self.armed_at = 0.0
        self.steps = 0
        self.janitor: asyncio.Task | None = None
        self.marks: dict[str, dict[str, dict]] = {"desktop": {}, "practice": {}}  # what it drew, by screen
        self.mark_n = 0
        self.named: dict[str, list[str]] = {}  # Freefall's drawing ids -> marks
        self.warming = False
        # the connection to the engine
        self.ws = None
        self.ws_for: tuple = ()
        self.reader: asyncio.Task | None = None
        self.door = ModelDoor(self._ready, self._thinking, None, self._thought)
        self.seq = 0
        self.last_frame: tuple = ()       # (jpeg, small gray copy, (w, h), pointer)
        self.frame_of: tuple = ()         # which screen that is
        self.held: list[str] = []
        self.turn: asyncio.Future | None = None  # the task Freefall is on: -> (outcome, summary)
        self.turn_id = None
        self.adding: list[str] = []  # said while it works, on its way to Freefall
        self.added = asyncio.Event()
        self.said_more: list[str] = []
        self.look = asyncio.Lock()
        self.fields: dict = {}    # how to ask the model, once that's known
        self.still = 0            # looks at the screen in a row that showed nothing new
        self.glanced = 0.0        # when it last watched something move
        self.glance: tuple = ()   # what that looked like (as last_frame)
        self.waiting = False      # it's on a "wait" line
        self.attend_until = 0.0
        self.attending: asyncio.Task | None = None
        self.at_it: set = set()   # the tasks Freefall has going ("sent": it hasn't said yet)
        self.free = asyncio.Event()  # it has none
        self.free.set()
        self.said: list[str] = []
        self.did: list[str] = []
        self.failure: tuple[str, str] | None = None
        self.acting: asyncio.Task | None = None
        self.doing = False        # in the middle of a line
        self.shown_after = 0.0    # when the screen has had time to react to the last one
        self.speed = SPEEDS['balanced']
        self.sent_at = 0.0
        self.refused = ""  # why, when its last question didn't get a yes
        self.thought = 0  # how many times this task asked the model

    # ---------------------------------------------------------------- outside controls

    def status(self) -> dict:
        return {"state": self.state, "kind": self.kind, "task": self.current, "model": self.model, "steps": self.steps,
                "pause_reason": self.pause_reason, "run": self.log.id, "events": len(self.log.events), "asking": list(self.pending)}

    def emit(self, ev: dict):
        self.log.emit(ev)
        speak.on_event(ev)

    def _set(self, state: str, **extra):
        self.state = state
        self.emit({"type": "status", **self.status(), **extra})

    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    async def start(self, text: str, kind: str = "desktop") -> dict:
        words = plain(text)
        if self.busy():
            self._heard(text, words)
            return self.status()
        if words in STOP:  # nothing is running
            return self.status()
        if len(self.log.events) > 4000:
            self.clear()
        self.kind = "practice" if kind == "practice" else "desktop"
        self.cancel = asyncio.Event()
        self.resume = asyncio.Event()
        self.resume.set()
        self.inbox, self.adding, self.current, self.steps, self.pause_reason = [], [], text, 0, ""
        self.emit({"type": "task", "id": uuid.uuid4().hex[:8], "text": text, "kind": self.kind, "t": time.time()})
        self._set("starting")
        self.task = asyncio.create_task(self._run(text))
        self._ensure_janitor()
        return self.status()

    def _heard(self, text: str, words: str):
        """Something you said while it's working: stop and pause act at once, yes and no answer its question,
        and anything else is added to the task."""
        if words in STOP:
            self.stop()
        elif self.pending and words in (YES | NO):
            self.answer(list(self.pending)[-1], words in YES)
        elif words in PAUSE:
            self.pause()
        elif self.state == "paused" and words in RESUME:
            self.do_resume()
        else:
            self.say(text)

    def say(self, text: str):
        """Something more while it's working. It joins the task without stopping it; if the task turns out to be
        over, it's the next one. A change of mind ("no, make it blue") stops what it's doing first."""
        self.emit({"type": "say", "text": text, "t": time.time()})
        self.said_more.append(text)
        if self.state == "paused":
            self.inbox.append(text)
            self.do_resume()
        elif self.pending or CHANGE.search(plain(text)):
            self.inbox.append(text)
            self._halt()
        elif self.turn_id is not None and self.turn and not self.turn.done():
            self._add(text)
        else:
            self.inbox.append(text)

    def _add(self, text: str):
        self.adding.append(text)
        self.added.clear()
        self._later(self._send("input.text.add", text=text))

    def stop(self):
        if not self.busy():
            return False
        self.cancel.set()
        self.resume.set()
        self._halt("escape")
        return True

    def pause(self, reason: str = "Paused. Press Resume to carry on."):
        if self.state in ("running", "starting", "asking"):
            self.pause_reason = reason
            self.resume.clear()
            self._set("paused")
            self._halt()

    def do_resume(self):
        if self.state == "paused":
            self.pause_reason = ""
            self._rearm()
            self.resume.set()
            self._set("running")

    def answer(self, aid: str, value) -> bool:
        """Your yes or no to something it asked."""
        if aid not in self.pending:
            return False
        self.refused = "" if value is True else "You said no, so I stopped there."
        self._asked(aid, bool(value) if value is not None else None)
        self._later(self._send("confirm.reply", confirm_id=aid, approved=value is True))
        return True

    def _asked(self, aid: str, value):
        mark = self.pending.pop(aid, "")
        if mark:
            self.clear_marks(self.kind, [mark])
        self.emit({"type": "answered", "id": aid, "answer": value})
        if not self.cancel.is_set() and self.state == "asking" and not self.pending:
            self._rearm()  # you used the mouse to answer: that isn't taking over
            self._set("running")

    def _rearm(self):
        self.armed_at = time.time()
        get(self.kind).pointer = None  # you may have moved it: read it again

    # ---------------------------------------------------------------- notes and drawings on the screen

    def add_mark(self, kind: str, mark: dict, ttl: float = 0) -> str:
        self.mark_n += 1
        mid = f"m{self.mark_n}"
        mark = {"id": mid, **mark, "t": time.time()}
        self.marks.setdefault(kind, {})[mid] = mark
        self.emit({"type": "mark", "kind": kind, "mark": mark})
        if ttl:
            asyncio.get_running_loop().call_later(ttl, lambda: self.clear_marks(kind, [mid]))
        return mid

    def update_mark(self, kind: str, mid: str, **changes) -> dict:
        m = self.marks.get(kind, {}).get(mid)
        if not m:
            raise ValueError(f"there's no mark {mid} on the screen")
        m.update(changes)
        self.emit({"type": "mark", "kind": kind, "mark": m})
        return m

    def clear_marks(self, kind: str, ids: list[str] | None = None) -> int:
        have = self.marks.setdefault(kind, {})
        gone = [i for i in (ids if ids else list(have)) if i in have]
        for i in gone:
            del have[i]
        if gone or not ids:
            self.emit({"type": "unmark", "kind": kind, "ids": gone if ids else []})
        return len(gone)

    def clear(self):
        """Start a fresh log (and forget earlier tasks). Pages following the old one are told to switch."""
        if not self.busy():
            old = self.log
            self.log = self._Run("computer")
            self._later(self._hang_up())
            old.done = True

            async def wake():
                async with old.cond:
                    old.cond.notify_all()
            self._later(wake())
        return self.log.id

    @staticmethod
    def _later(coro):
        t = asyncio.ensure_future(coro)
        _background.add(t)
        t.add_done_callback(_background.discard)

    # ---------------------------------------------------------------- the model

    async def _pick_model(self, s: dict) -> tuple[str, dict]:
        models = await ollama.list_models()
        names = [m["name"] for m in models]
        order = [s.get("computer_model"), s.get("default_model"), *names]
        if not s.get("computer_model") and s.get("computer_model_speed") == "fastest":
            # Fastest: the smallest model that can see (smaller runs faster, and more of it fits on the card)
            order = [m["name"] for m in sorted(models, key=lambda m: m.get("size") or 1e15)]
        for cand in order:
            if cand and cand in names:
                info = await ollama.show(cand)
                if info.get("vision"):
                    return cand, info
        raise RuntimeError("No installed language model can see pictures. Download one that can (for example Qwen 3.6) "
                           "from Models, or pick one in this page's settings.")

    async def _context(self, model: str, s: dict, info: dict) -> int:
        """The context size to ask for: whatever the model is already loaded with (asking for another size
        loads it again, which takes seconds), else 16k, which a task never outgrows."""
        for m in await ollama.running():
            if m["name"] == model and (m.get("context") or 0) >= 8192:
                return int(m["context"])
        want = int(s.get("computer_num_ctx") or 16384)
        return min(want, int(info["context_max"])) if info.get("context_max") else want

    async def warm(self) -> str:
        """Load the model now (when you share the screen or open the bar), so the first step doesn't wait for it."""
        if self.busy() or self.warming:
            return self.model or ""
        self.warming = True
        try:
            s = {**config.load(), **config.OVERRIDES}
            model, info = await self._pick_model(s)
            fresh = model not in ollama.BATCH  # loaded some other way: once more, reading in bigger bites
            ollama.BATCH.setdefault(model, BATCH)
            if not fresh and any(m["name"] == model for m in await ollama.running()):
                return model
            await self._free_card(s)
            await ollama.load(model, await self._context(model, s, info), s.get("keep_alive", "15m"))
            log.info("computer: %s is loaded and ready", model)
            return model
        except Exception as e:  # noqa: BLE001
            log.info("computer: couldn't load the model ahead (%s)", e)
            return ""
        finally:
            self.warming = False

    async def _ready(self) -> dict:
        """The engine is about to ask the model for a step: which model, loaded and ready, and how."""
        s = {**config.load(), **config.OVERRIDES}
        self.model, info = await self._pick_model(s)
        if not any(m["name"] == self.model for m in await ollama.running()):
            self.emit({"type": "notice", "text": f"Loading {self.model.split('/')[-1]}… the first step takes longer."})
            await self._free_card(s)
        return await self._fields(self.model, s, info)

    async def _fields(self, model: str, s: dict, info: dict) -> dict:
        ollama.BATCH.setdefault(model, BATCH)
        fields = {"model": model, "options": {"num_ctx": await self._context(model, s, info), "num_batch": BATCH}, "keep_alive": s.get("keep_alive", "15m")}
        if info.get("thinking"):
            fields["think"] = ollama.think_value(info, bool(s.get("computer_think")), "low")
        self.door.live = s.get("computer_sees") != "pictures" and can_watch(info)
        self.fields = dict(fields)  # the door takes the options out of the one it gets
        return fields

    # ---------------------------------------------------------------- reading the screen ahead

    def attend(self, kind: str = "", seconds: float = ATTEND):
        """You're talking to it, or about to: keep the model up to date with the screen, so it starts at once."""
        if not self.busy() and kind in ("desktop", "practice"):
            self.kind = kind
        self.attend_until = max(self.attend_until, time.time() + seconds)
        if self.attending is None or self.attending.done():
            self.attending = asyncio.ensure_future(self._attend())

    def _side(self, s: dict) -> int:
        """How big a picture of the screen it gets (the longer side)."""
        return (SIDES if self.door.live else DETAIL).get(s.get("computer_detail") or "fast", SIDES["fast"] if self.door.live else 1280)

    async def _show(self, moving: bool):
        """Play the newest frame to the model, if it isn't reading or writing: the whole of it once the screen is
        still, a small one now and then while things move (`moving`)."""
        if not self.last_frame or not self.fields or self.door.occupied:
            return
        jpeg = self.last_frame[0]
        if not self.still and (self.door.video.frames or not self.door.live):  # (a video starts with a full one)
            if not (moving and self.door.live) or time.time() - self.glanced < GLANCE:
                return
            self.glanced = time.time()
            jpeg = (await asyncio.to_thread(square, jpeg, SMALL))[0]
        await self.door.read_ahead(jpeg, dict(self.fields))

    def _show_later(self, moving: bool = False):
        """The same without waiting for it (a task's screen has to be watched for your hand on the mouse)."""
        async def show():
            try:
                await self._show(moving)
            except Exception as e:  # noqa: BLE001
                log.info("computer: a frame wasn't read ahead (%s)", e)
        if self.door.live and not self.door.occupied:
            self._later(show())

    async def _peek(self, screen: Screen, side: int):
        """A look at what's going on during a "wait", for the model only: Freefall takes the first picture that
        changed as the line's result."""
        if self.door.occupied or time.time() - self.glanced < GLANCE:
            return
        self.glanced = time.time()
        jpeg = await screen.frame(fresh=0.06)
        small, size, gray, rect, spot = await asyncio.to_thread(_look, jpeg, side, self.glance or self.last_frame, None, screen.size[0],
                                                               bool(bar_url(screen.kind)), True)
        self.glance = (small, gray, size, spot)
        if rect:
            await self.door.read_ahead((await asyncio.to_thread(square, small, SMALL))[0], dict(self.fields))

    async def _attend(self):
        ready_at = 0.0
        while time.time() < self.attend_until:
            await asyncio.sleep(0.3)
            screen = get(self.kind)
            from ..generate import generator
            if any(j.status == "running" for j in list(generator.jobs.values())):
                continue  # the graphics card is making a picture
            if self.busy() or (await screen.status()).get("state") != "live":
                continue
            try:
                s = {**config.load(), **config.OVERRIDES}
                if time.time() - ready_at > 20:
                    if not await self.warm():
                        return
                    model, info = await self._pick_model(s)
                    await self._fields(model, s, info)
                    ready_at = time.time()
                    await self._connect(s, screen)
                async with self.look:
                    if not self.busy():
                        await self._see(screen, self._side(s))
                if not self.busy():
                    await self._show(moving=True)
            except Exception as e:  # noqa: BLE001
                log.info("computer: not reading the screen ahead (%s)", e)
                return

    def _thinking(self):
        self.steps += 1
        self.thought += 1
        self.emit({"type": "status", **self.status()})  # so the page's step count keeps up
        self.emit({"type": "step", "n": self.steps, "phase": "thinking"})

    def _thought(self, ms: int, usage: dict):
        if self.busy():
            self.emit({"type": "step", "n": self.steps, "phase": "written", "ms": ms, "tokens": usage.get("completion_tokens")})

    async def _free_card(self, s: dict):
        """Give the language model the graphics card, as Chat does."""
        try:
            from .. import sfx, tts
            from ..comfy import comfy
            tts.release_for_other_work()
            sfx.release_for_other_work()
            # ComfyUI's own memory report can miss what it holds (it showed 33 MB while holding 11.7 GB), so
            # ask it to let go whenever it's running: it's one quick request, and nothing is lost but a cache
            from .. import procs
            if s.get("smart_vram") and await procs.comfy_up():
                before = await _card_free()
                await comfy.free(force=True)
                # a model that loaded while ComfyUI held the card sits partly on the processor: load it again
                if before is not None and (await _card_free() or 0) - before > 1024**3:
                    for m in await ollama.running():
                        if m.get("size") and m.get("vram", 0) < m["size"] * 0.95:
                            await ollama.unload(m["name"])
        except Exception:  # noqa: BLE001
            log.exception("freeing the graphics card")

    # ---------------------------------------------------------------- the connection to Freefall

    async def _connect(self, s: dict, screen: Screen):
        import websockets
        confirm = s.get("computer_confirm") or "risky"
        await self.door.open()
        started = await engine.ensure({
            "provider": "openai-compatible:prism", "openai_compatible_base_url": self.door.url, "door_key": self.door.key,
            "coordinate_space": "norm1000", "decider": "local", "stt": "off", "grounder": "", "pointer": "", "app_notes": "false",
            "max_turns": int(s.get("computer_max_steps") or 60), "max_seconds": 1800,
            # "every": anything that acts counts as risky, so each waits for your yes
            "risk_threshold": 0 if confirm == "every" else 0.6, "risk_fast_path": "false" if confirm == "every" else "true"})
        want = (screen.kind, confirm, tuple(screen.size))
        if self.ws and not started and self.ws_for == want and self.reader and not self.reader.done():
            return
        await self._hang_up()
        self.ws = await websockets.connect(f"ws://127.0.0.1:{engine.port}/v1/session", max_size=16 * 2**20, proxy=None)
        fields, expect = engine.proof()
        w, h = screen.size
        await self._send("session.create", client="prism", displays=[{"id": 1, "width_pt": w, "height_pt": h, "scale": 1, "origin": [0, 0]}],
                         # Drive (the real mouse and keyboard) is what sharing your screen with Prism allows
                         modes=["dry-run", "drive"], mode="drive", drive_consent=True, input_backend="prism", capture="screen",
                         capabilities=["draw", "draw.visible"], confirmations=confirm != "never",
                         platform=platform_name(screen.kind), app_notes=False, **fields)
        first = json.loads(await asyncio.wait_for(self.ws.recv(), 10))
        if first.get("type") != "session.created" or first["data"].get("owner_proof") != expect:
            await self._hang_up()
            raise RuntimeError("Freefall didn't accept the connection.")
        self.ws_for, self.seq, self.held = want, 0, []
        if self.frame_of != (screen.kind, w, h):
            self.frame_of, self.last_frame = (screen.kind, w, h), ()
            self.door.video.clear()
        if not self.door.system:
            self.door.system = instructions(screen.kind)
        self.reader = asyncio.create_task(self._read(self.ws))
        await self._send("memory.set", text=self._about(screen, s))

    def _about(self, screen: Screen, s: dict) -> str:
        """What Freefall is told about this computer (its "memory", which also lets it keep earlier tasks in mind)."""
        from datetime import datetime
        if screen.kind == "practice":
            where = ("The practice screen: a pretend desktop with Notes, Files, Calculator, Mail and Paint icons on the left. "
                     'open "Notes" and so on works for those five apps.')
        else:
            where = "Windows." if system.WINDOWS else "Linux with a KDE Plasma desktop."
        mine = str(s.get("computer_instructions") or "").strip()
        return (f"The computer: {where} Today is {datetime.now():%A %d %B %Y}."
                + (f"\nHow the user likes things done: {mine}" if mine else ""))[:1900]

    async def _send(self, kind: str, **data):
        if self.ws:
            with contextlib.suppress(Exception):  # a closed line ends the task in _read
                await self.ws.send(json.dumps({"type": kind, "data": data}))

    async def _hang_up(self):
        ws, self.ws = self.ws, None
        self.at_it.clear()
        self.free.set()
        if self.reader:
            self.reader.cancel()
            self.reader = None
        if ws:
            with contextlib.suppress(Exception):
                await ws.close()

    def _halt(self, scope: str = "user-input"):
        """Tell Freefall to stop this instant (you took the mouse, said stop, or have something to add)."""
        if self.acting:
            self.acting.cancel()
        for aid in list(self.pending):
            self._asked(aid, None)
        if self.ws:
            self._later(self._send("computer.input.nack", scope=scope))
        if self.turn and not self.turn.done():
            self.turn.set_result(("stopped", ""))

    async def _read(self, ws):
        """What Freefall sends: lines to do, questions, drawings, and how the task is going."""
        try:
            async for raw in ws:
                if isinstance(raw, bytes):
                    continue
                msg = json.loads(raw)
                try:
                    self._got(msg["type"], msg["data"])
                except Exception:  # noqa: BLE001
                    log.exception("handling %s from Freefall", msg.get("type"))
        except Exception as e:  # noqa: BLE001
            log.info("the line to Freefall closed: %s", e)
        finally:
            if self.ws is ws and self.turn and not self.turn.done():
                self.turn.set_result(("failed", "Freefall stopped unexpectedly (data/logs/freefall.log)."))

    def _going(self, tid, on: bool):
        if on:
            self.at_it.add(tid)
        else:
            self.at_it.discard(tid)
        self.free.clear() if self.at_it else self.free.set()

    def _got(self, kind: str, d: dict):
        live = self.turn is not None and not self.turn.done()
        if kind == "error":
            self._going("sent", False)
        elif kind == "task.updated" and d.get("origin") == "user":
            self._going(d["task_id"], d["state"] == "active")
            if d["state"] == "active":
                self._going("sent", False)
        if kind == "computer.commands":
            if live and not self.cancel.is_set() and self.state != "paused":
                self.acting = asyncio.ensure_future(self._lines(d.get("cmds") or []))
        elif kind == "confirm.request" and live:
            self._question(d)
        elif kind == "input.text.added":
            if d.get("text") in self.adding:
                self.adding.remove(d["text"])
                if not d.get("ok"):  # it had just finished: that's the next task
                    self.inbox.append(d["text"])
            if not self.adding:
                self.added.set()
        elif kind == "say" and live:
            self.said.append(d["text"])
            self._first_step()
            self.emit({"type": "text", "text": d["text"] + " "})
            speak.say(d["text"])
        elif kind == "computer.safety.finished" and live:
            for aid in list(self.pending):  # nobody answered in time, so it wasn't done
                self.refused = "It needed your OK and didn't get an answer, so I stopped there."
                self._asked(aid, None)
            if d.get("outcome") == "block" and not self.refused and d.get("reason") != "repeated action":
                self.refused = f"Freefall's safety check refused the next step, so I stopped there ({d.get('reason') or 'not safe'})."
        elif kind == "error":
            self.failure = (d.get("code") or "", d.get("message") or "Something went wrong.")
            if live and self.turn_id is None and self.failure[0] in ("bad_event", "missing_key", "dry_run_only"):
                self.turn.set_result(("failed", self.failure[1]))
        elif kind == "task.updated" and live and d.get("origin") == "user":
            if self.turn_id is None and d["state"] == "active":
                self.turn_id = d["task_id"]
                for text in self.inbox:  # said while it was starting
                    self._add(text)
                self.inbox = []
            elif d["task_id"] == self.turn_id and d["state"] in ("done", "stopped"):
                notes = d.get("notes") or []
                last = notes[-1] if isinstance(notes, list) and notes else ""
                last = last.get("text", "") if isinstance(last, dict) else str(last)
                if d["state"] == "done":
                    summary = last if last and last not in ("done", "asked") and not last.startswith("instant: ") else " ".join(self.said[-2:])
                    self.turn.set_result(("done", summary))
                else:
                    code, why = self.failure or ("", last or "It stopped.")
                    if self.refused:
                        self.turn.set_result(("refused", self.refused))
                    else:
                        self.turn.set_result(("limit" if code == "max_turns" else "failed", why))

    def _question(self, d: dict):
        """Freefall wants your yes before a line. Shows what and, for a click, where."""
        w, h = self.last_frame[2]
        # "click 640 300 (button "Send")": the line, then what Freefall says about it
        cuts = [m.start() for m in re.finditer(r" \(", d["summary"])]
        cmd, extra = parse_line(d["summary"], width=w, height=h), ""
        for i in reversed(cuts):
            if isinstance(cmd, Command):
                break
            cmd, extra = parse_line(d["summary"][:i], width=w, height=h), d["summary"][i + 2:]
        text, mark = d["summary"], ""
        if isinstance(cmd, Command):
            text = describe(cmd)[1]
            if "x" in cmd.args and cmd.verb in ("click", "double"):
                text = text.removesuffix(" here") + ("" if cmd.args.get("target") else " the spot circled on the screen")
                mark = self.add_mark(self.kind, {"kind": "circle", "at": self._norm(cmd.args["x"], cmd.args["y"]), "color": "red"}, ttl=62)
            if cmd.verb in ("press", "type") and extra and "unknown" not in extra:
                text += f" ({extra}"
        self._set("asking")
        self.pending[d["confirm_id"]] = mark
        self.emit({"type": "ask", "id": d["confirm_id"], "kind": "confirm", "text": text})

    # ---------------------------------------------------------------- the screen it sees

    def _norm(self, x, y) -> list[float]:
        w, h = self.last_frame[2]
        return [round(x / w * 1000, 1), round(y / h * 1000, 1)]

    async def _see(self, screen: Screen, side: int, force: bool = True):
        """Look at the screen. What changed since the last look ([x, y, w, h]), None when nothing did (the last
        picture stays, to the byte), or False when a line started meanwhile."""
        cur = (await screen.state()).get("cursor")
        jpeg = await screen.frame(fresh=0.06)
        small, size, gray, rect, spot = await asyncio.to_thread(
            _look, jpeg, side, self.last_frame, cur and (cur[0] / screen.size[0], cur[1] / screen.size[1]), screen.size[0],
            bool(bar_url(screen.kind)), self.door.live or screen.size[0] > 1.9 * screen.size[1])
        if self.doing and not force:
            return False
        self.still = 0 if rect is not None else self.still + 1
        if rect is not None:
            self.last_frame = (small, gray, size, spot)
        return rect

    async def _frame(self, screen: Screen, side: int, force: bool = False):
        """Send the screen as it is now, saying what part changed (an unchanged picture goes as it was)."""
        at = time.time()
        async with self.look:
            rect = await self._see(screen, side, force)
        if rect is False or (rect is None and not force and time.time() - self.sent_at < 1.0):
            return
        small, _, size, _ = self.last_frame
        if force:  # it may have changed since the last one that was sent
            rect = [0, 0, *size]
        self.seq += 1
        self.sent_at = time.time()
        if self.ws:
            await self.ws.send(HEADER.pack(1, self.sent_at, self.seq) + small)
            await self._send("media.frame.meta", seq=self.seq, width=size[0], height=size[1], display=1, scale=1, changed_rect=rect or [], captured=at,
                             **({"pointer": self.last_frame[3]} if self.last_frame[3] else {}))

    async def _watch(self, screen: Screen, side: int):
        """While a task runs: keep the screen coming, and notice you taking the mouse or pressing the stop key."""
        misses = 0
        while True:
            await asyncio.sleep(0.06)
            try:
                await self._interrupted(screen)
                # not halfway through a line: Freefall takes the first picture that changed as its result
                if not self.doing and time.time() > self.shown_after:
                    await self._frame(screen, side)
                    if self.state in ("paused", "asking"):  # it's your turn: it watches what you do
                        self._show_later(moving=True)
                    elif self.still >= 2:
                        self._show_later()
                elif self.waiting and self.door.live:
                    self._later(self._peek(screen, side))
                misses = 0
            except ScreenError as e:
                misses += 1
                if misses > 20 and self.turn and not self.turn.done():
                    self.turn.set_result(("failed", str(e)))
                    return
                await asyncio.sleep(0.25)

    async def _report(self, screen: Screen) -> str:
        """Tell Freefall what's held down, where the pointer is and whether a browser is in front (for "go back"
        and such). Not other apps: they're often called something else here than what it was asked to open
        ("Calculator" is org.kde.kcalc), and it would take that for the wrong app. Returns the window in front."""
        st = await screen.state()
        front = next((w for w in st.get("windows") or [] if w.get("active")), None) or {}
        cur = st.get("cursor")
        focus = st.get("focus")  # the control with the keyboard, when the screen can tell
        await self._send("client.state", held=self.held, frontmost_app=browser_name(front), drive_consent=True,
                         **({"pointer": {"x": cur[0], "y": cur[1]}} if cur else {}), **({"ax_focus": focus} if focus else {}))
        return str(front.get("id") or "")

    async def _interrupted(self, screen: Screen) -> bool:
        """You moved the mouse (pause) or pressed the stop key (stop) since it last checked."""
        if self.cancel.is_set():
            return True
        try:
            st = await screen.state()
        except ScreenError:
            return False
        now = time.time()
        if st.get("stop_ago") is not None and now - st["stop_ago"] > self.armed_at:
            self.emit({"type": "notice", "text": "You pressed the stop key."})
            self.stop()
            return True
        if st.get("user_moved_ago") is not None and now - st["user_moved_ago"] > self.armed_at:
            self.pause("You moved the mouse, so it stopped to let you take over. Press Resume (or send a message) to let it carry on.")
            return True
        return False

    # ---------------------------------------------------------------- a task

    async def _run(self, text: str):
        s = {**config.load(), **config.OVERRIDES}
        screen = get(self.kind)
        outcome, summary, watcher = "stopped", "", None
        try:
            await screen.connect()
            await self._connect(s, screen)
            with contextlib.suppress(Exception):  # whether it can watch, which sets the shape of the frames
                model, info = await asyncio.wait_for(self._pick_model(s), 2)  # (simple things need no model at all)
                await self._fields(model, s, info)
            side = self._side(s)
            self.speed = SPEEDS.get(s.get("computer_speed") or "balanced", SPEEDS["balanced"])
            self.sent_at = 0.0
            self._rearm()
            if self.state == "starting":
                self._set("running")
            asked = text
            self.did, self.thought = [], 0
            again = False
            while not self.cancel.is_set():
                await self.resume.wait()
                if self.cancel.is_set():
                    break
                if again and self.inbox:
                    extra, self.inbox = self.inbox, []
                    text += "\nThe user added while you worked: " + " / ".join(extra)
                    asked = text
                if self.did:
                    asked = text + "\n(You were interrupted. Carry on from what the screen shows now. You had done: " + "; ".join(self.did[-10:]) + ")"
                self.said, self.failure, self.turn_id, self.refused = [], None, None, ""
                self.turn = asyncio.get_running_loop().create_future()
                await self._report(screen)
                await self._frame(screen, side, force=True)
                if watcher is None:
                    watcher = asyncio.create_task(self._watch(screen, side))
                where = (await screen.state()).get("cursor")
                try:  # after a stop, the one before has to be over first, or this one is turned away
                    await asyncio.wait_for(self.free.wait(), 5)
                except asyncio.TimeoutError:
                    raise RuntimeError("Freefall is still busy with the last thing. Try again.") from None
                again = True
                if self.turn.done():  # you said something else (or stop) meanwhile
                    continue
                self._going("sent", True)
                await self._send("input.text.append", text=asked[:4000], **({"pointer": {"x": where[0], "y": where[1]}} if where else {}))
                outcome, summary = await self.turn
                if outcome == "stopped":
                    continue  # paused, or you changed your mind (or stop: that ends the loop)
                if self.adding:  # did what you just said make it into this one?
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(self.added.wait(), 1.5)
                if not self.inbox or self.cancel.is_set() or not self.reader or self.reader.done():
                    break
                self._finish(outcome, summary)  # what you said meanwhile is the next task
                text = asked = self.current = self.inbox.pop(0)
                self.steps, self.did, self.thought, again = 0, [], 0, False
                self.emit({"type": "task", "id": uuid.uuid4().hex[:8], "text": text, "kind": self.kind, "t": time.time(), "said": True})
                self._set("running")
        except asyncio.CancelledError:
            outcome = "stopped"
        except (ScreenError, ollama.OllamaError, RuntimeError, OSError) as e:
            why = str(e) or ("The screen or the model took too long to answer." if isinstance(e, TimeoutError) else type(e).__name__)
            log.warning("computer task failed: %s", why)
            outcome, summary = "failed", why
        except Exception as e:  # noqa: BLE001
            log.exception("computer task crashed")
            outcome, summary = "failed", f"Something went wrong: {e}"
        finally:
            if watcher:
                watcher.cancel()
            if self.acting:
                self.acting.cancel()
            await self._let_go(screen)
            if self.cancel.is_set() and outcome not in ("done", "failed"):
                outcome, summary = "stopped", ""
            self._finish(outcome, summary)
            self.turn, self.turn_id = None, None
            left, self.inbox, self.adding = [*self.inbox, *self.adding], [], []
            self.current = ""
            self._set("idle")
            if left and not self.cancel.is_set():  # said in the very last moment
                asyncio.get_running_loop().call_soon(lambda: self._later(self.start(" / ".join(left), self.kind)))
            self.attend(seconds=20)

    def _finish(self, outcome: str, summary: str):
        if outcome == "refused":
            outcome = "stopped"
        if outcome == "failed":
            self.emit({"type": "error", "text": summary})
        self.emit({"type": "end", "outcome": outcome, "summary": summary, "steps": self.steps, "t": time.time(),
                   **({"instant": True} if outcome == "done" and self.thought == 0 else {})})

    # ---------------------------------------------------------------- doing what it's told

    def _first_step(self):
        """Instant commands never ask the model, so their one step starts with what they do."""
        if self.steps == 0:
            self.steps = 1
            self.emit({"type": "step", "n": 1, "phase": "thinking"})

    async def _lines(self, cmds: list[dict]):
        """Do Freefall's lines, answering each with how it went."""
        screen = get(self.kind)
        for c in cmds:
            res = {"cmd_id": c["cmd_id"], "ok": False}
            aid = uuid.uuid4().hex[:8]
            shown = False
            try:
                w, h = self.last_frame[2]
                cmd = parse_line(c["line"], width=w, height=h)
                if not isinstance(cmd, Command):
                    raise ValueError("bad_command")
                shown = cmd.verb not in ("say", "done", "note", "task")
                if shown:
                    self._first_step()
                    name, text = describe(cmd)
                    ev = {"type": "action", "id": aid, "name": name, "args": cmd.args, "label": text}
                    if "x" in cmd.args or "x1" in cmd.args:
                        ev["at"] = self._norm(cmd.args.get("x", cmd.args.get("x1")), cmd.args.get("y", cmd.args.get("y1")))
                    if cmd.verb == "drag":
                        ev["to"] = self._norm(cmd.args["x2"], cmd.args["y2"])
                    self.emit(ev)
                if await self._interrupted(screen):
                    return
                self.doing = True
                observed = await self._do(screen, cmd)
                res.update(ok=True, at=time.time(), **({"observed": observed} if observed else {}))
                if shown:
                    self.did.append(c["line"][:80])
                    self.door.video.done(text)
                    self.emit({"type": "action_done", "id": aid, "ok": True, "result": "Done."})
            except asyncio.CancelledError:
                if shown:
                    self.emit({"type": "action_done", "id": aid, "ok": False, "result": "Stopped."})
                raise
            except (ValueError, ScreenError, KeyError) as e:
                res["error"] = (str(e) or type(e).__name__)[:200]
                if shown:
                    self.emit({"type": "action_done", "id": aid, "ok": False, "result": res["error"]})
            finally:
                self.doing, self.shown_after = False, time.time() + (0.15 if shown else 0)
            await self._send("computer.command.results", results=[res])

    async def _do(self, screen: Screen, cmd: Command) -> dict | None:
        a, v = cmd.args, cmd.verb
        glide_s, cps = self.speed
        fw, fh = self.last_frame[2]
        W, H = screen.size

        def px(x, y):
            return (x + 0.5) * W / fw, (y + 0.5) * H / fh

        async def go(x, y, share=1.0):
            to = px(x, y)
            far = distance(screen.pointer, to) if screen.pointer else W / 3
            await screen.glide(*to, glide_s * share * (0.35 + 0.65 * min(far / max(W, 1), 1)) if glide_s else 0,
                               lambda: self._interrupted(screen))
            if self.state == "paused" or self.cancel.is_set():
                raise asyncio.CancelledError

        if v in ("click", "double"):
            await go(a["x"], a["y"])
            await screen.click(a.get("button") or "left", 2 if v == "double" else int(a.get("count") or 1))
        elif v == "move":
            await go(a["x"], a["y"], 0.3 if "mouse" in self.held else 1)
        elif v == "drag":
            await go(a["x1"], a["y1"], 0.4)
            far = distance(px(a["x1"], a["y1"]), px(a["x2"], a["y2"])) / max(W, 1)
            await screen.drag_to(*px(a["x2"], a["y2"]), 0.1 + min(far, 0.5) * (glide_s + 0.1))  # quick: a drawing is dozens
        elif v == "scroll":
            await go(a["x"], a["y"], 0.6)
            await screen.scroll(_notches(a["dx"]), _notches(a["dy"]))
        elif v == "type":
            text = a["text"]
            await screen.type_text(text, max(cps, len(text) / TYPE_LIMIT) if cps else 0)
        elif v == "press":
            await screen.press([key_name(k) for k in a["keys"]])
        elif v in ("hold", "release"):
            await self._hold(screen, v == "hold", a)
        elif v == "open":
            before = await self._report(screen)
            try:
                await screen.open(a["text"])
            except ScreenError:
                if plain(a["text"]) not in PAINT or not paint_url():
                    raise
                await screen.open(paint_url())  # no paint program here: Prism's own
            for _ in range(15):  # until its window is in front (it may take a moment, or already be there)
                await asyncio.sleep(0.1)
                now = await self._report(screen)
                if now and now != before:
                    break
            return {"open": "url" if "://" in a["text"] else "app"}
        elif v == "wait":
            n, t1 = len(self.said_more), time.time() + a["ms"] / 1000
            self.glance, self.glanced = (), time.time()
            try:
                while time.time() < t1 and len(self.said_more) == n:  # (you saying something more ends it)
                    self.waiting = t1 - time.time() > GLANCE  # near the end it's the result it should be reading
                    await asyncio.sleep(0.05)
            finally:
                self.waiting = False
        elif v == "copy":
            raise ValueError("bad_command: copying a picture isn't available here")
        elif v not in ("say", "done", "note", "task", "inspect"):
            self._draw(v, a)
        if v in ("click", "double", "press", "type", "drag"):
            await self._report(screen)
        return None

    async def _hold(self, screen: Screen, down: bool, a: dict):
        if a["key"] == "all":
            return await self._let_go(screen)
        name = "mouse" if a["key"] == "mouse" else key_name(a["key"])
        if name == "mouse":
            await screen._button(a.get("button") or "left", down)
        else:
            await screen._key(name, down)
        self.held = [k for k in self.held if k != name] + ([name] if down else [])
        await self._report(screen)

    async def _let_go(self, screen: Screen):
        """Nothing stays held down, however a task ends."""
        for k in self.held:
            with contextlib.suppress(Exception):
                await (screen._button("left", False) if k == "mouse" else screen._key(k, False))
        if self.held:
            self.held = []
            with contextlib.suppress(Exception):
                await self._report(screen)

    def _draw(self, v: str, a: dict):
        """Freefall's drawings, as marks on the screen."""
        if v == "answer":
            self.said.append(a["text"])
            self.emit({"type": "text", "text": a["text"] + "\n"})
            speak.say(a["text"])
            return
        if v in ("clear", "erase"):
            ids = self.named.pop(a["id"], []) if a.get("id") else None
            if ids is None or ids:
                self.clear_marks(self.kind, ids)
            return
        color = a.get("color") if a.get("color") in COLORS else "orange"
        ttl = 0 if a.get("keep") else 12
        n = self._norm
        new: list[dict] = []
        text = str(a.get("label") or a.get("text") or "")
        if v in ("box", "highlight", "ellipse"):
            new.append({"kind": "circle" if v == "ellipse" else "box", "at": n(a["x"], a["y"]), "to": n(a["x"] + a["w"], a["y"] + a["h"]), "color": color})
            if v == "ellipse":
                new[0].update(at=n(a["x"] + a["w"] / 2, a["y"] + a["h"] / 2))
                new[0].pop("to")
        elif v == "circle":
            new.append({"kind": "circle", "at": n(a["x"], a["y"]), "color": color})
        elif v in ("arrow", "line"):
            new.append({"kind": v, "at": n(a["x1"], a["y1"]), "to": n(a["x2"], a["y2"]), "color": color})
        elif v in ("stroke", "pen", "marker"):
            pts = [list(p) for p in a["pts"]] if v == "stroke" else [[a["x"], a["y"]]]
            for dx, dy in a.get("moves") or []:
                pts.append([pts[-1][0] + dx, pts[-1][1] + dy])
            new += [{"kind": "line", "at": n(*p), "to": n(*q), "color": color} for p, q in zip(pts, pts[1:])]
        elif v == "step":
            text = f"{a['n']}. {text}".rstrip(". ") if not text else f"{a['n']}. {text}"
        if text:
            x, y = a.get("x", a.get("x1")), a.get("y", a.get("y1"))
            new.append({"kind": "note", "at": n(x, y), "text": text[:400], "color": "white", "size": "m" if v == "card" else "s", "style": "box"})
        if a.get("id"):
            old = self.named.pop(a["id"], [])
            if old:
                self.clear_marks(self.kind, old)
        ids = [self.add_mark(self.kind, m, ttl=ttl) for m in new]
        if a.get("id"):
            self.named[a["id"]] = ids

    # ---------------------------------------------------------------- idle screens close themselves

    def _ensure_janitor(self):
        if self.janitor is None or self.janitor.done():
            self.janitor = asyncio.create_task(self._tidy())

    async def _tidy(self):
        from . import _screens
        while True:
            await asyncio.sleep(30)
            idle = float(config.get("computer_idle_minutes") or 3) * 60
            for scr in list(_screens.values()):
                if self.busy() and scr.kind == self.kind:
                    continue
                if time.time() - scr.last_used > idle:
                    try:
                        if (await scr.status()).get("state") == "live":
                            log.info("closing the idle %s screen", scr.kind)
                            await scr.disconnect()
                    except Exception:  # noqa: BLE001
                        pass


pilot = Pilot()
