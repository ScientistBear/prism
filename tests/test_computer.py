"""Computer: an AI using the mouse and keyboard. Freefall's engine runs for real, against a fake screen and a
scripted model; the practice screen and (on Windows) the real desktop are driven for real."""
import asyncio
import io
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from PIL import Image

from prism import computer, config, ollama, procs
from prism.computer import engine as engine_mod
from prism.computer import pilot as pilot_mod
from prism.computer.pilot import Pilot

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- parsing

@pytest.mark.parametrize("combo,keys", [
    ("Ctrl+Shift+S", ["ctrl", "shift", "s"]), ("ctrl++", ["ctrl", "+"]), ("Return", ["enter"]), ("cmd+space", ["super", "space"]),
    ("alt + tab", ["alt", "tab"]), ("Escape", ["esc"]), ("A", ["A"]), ("F5", ["f5"]),
])
def test_key_names(combo, keys):
    assert computer.parse_keys(combo) == keys


def test_unknown_keys_are_refused():
    with pytest.raises(ValueError):
        computer.parse_keys("ctrl+bogus")


# ---------------------------------------------------------------- the loop, against a fake screen

def _jpeg(w=320, h=160, n=0):
    out = io.BytesIO()
    img = Image.new("RGB", (w, h), (30, 60, 90))
    img.paste((n * 40 % 256, n * 90 % 256, 200), (w - 24, h - 24, w, h))
    img.save(out, "JPEG")
    return out.getvalue()


class FakeScreen(computer.Screen):
    kind = "desktop"

    def __init__(self):
        super().__init__()
        self.size = (2000, 1000)
        self.log = []
        self.moved_at = None
        self.pointer = (0, 0)

    async def connect(self):
        return await self.status()

    async def disconnect(self):
        pass

    async def status(self):
        return {"state": "live", "size": list(self.size), "windows": True}

    async def frame(self, fresh=0.0):
        return _jpeg(n=len(self.log))  # it looks different after each thing that's done to it

    async def state(self):
        ago = time.time() - self.moved_at if self.moved_at else None
        return {"cursor": list(self.pointer or (0, 0)), "user_moved_ago": ago, "stop_ago": None,
                "windows": [{"id": "7", "title": "Notes — groceries", "active": True}]}

    async def _move(self, x, y):
        self.log.append(("move", round(x), round(y)))

    async def _button(self, b, down):
        self.log.append(("button", b, down))

    async def _scroll(self, dx, dy):
        self.log.append(("scroll", dx, dy))

    async def _key(self, k, down):
        self.log.append(("key", k, down))

    async def _text(self, t):
        self.log.append(("text", t))

    async def focus(self, wid):
        self.log.append(("focus", wid))
        return True

    async def open(self, target):
        self.log.append(("open", target))
        return f"started {target}"


def _lines(text):
    """What the model writes, a few letters at a time."""
    return [{"message": {"content": text[i:i + 7]}} for i in range(0, len(text), 7)] + [{"done": True, "eval_count": 9, "eval_duration": 10**8}]


@pytest.fixture
def world(monkeypatch):
    """A fake screen and a scripted model; answers to questions come from `answers`."""
    # Freefall lets one agent act on a computer at a time, with a lock in the home folder: each test has its own
    home = tempfile.mkdtemp(prefix="pf")  # (short: a socket's path has to fit in 108 letters)
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)
    scr = FakeScreen()
    w = {"screen": scr, "replies": [], "sent": [], "answers": []}

    async def chat_stream(payload):
        w["sent"].append(payload)
        i = len(w["sent"]) - 1
        for ev in _lines(w["replies"][i] if i < len(w["replies"]) else 'done "ran out of script"'):
            yield ev

    async def list_models():
        return [{"name": "vis"}]

    async def show(name):
        return {"tools": True, "vision": True, "thinking": False, "context_max": 32768}

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "list_models", list_models)
    monkeypatch.setattr(ollama, "show", show)
    monkeypatch.setattr(ollama, "running", list_models)
    monkeypatch.setattr(ollama, "load", lambda *a: asyncio.sleep(0))
    monkeypatch.setattr(ollama, "BATCH", {})
    monkeypatch.setattr(pilot_mod, "get", lambda kind: scr)
    monkeypatch.setattr(procs, "comfy_up", lambda: asyncio.sleep(0, False))
    monkeypatch.setitem(config.OVERRIDES, "computer_speed", "instant")
    monkeypatch.setitem(config.OVERRIDES, "computer_confirm", "risky")
    yield w
    engine_mod.engine.stop()
    shutil.rmtree(home, ignore_errors=True)


def _go(w, task="do it", hook=None):
    async def run():
        p = Pilot()
        await p.start(task)
        seen, t0 = 0, time.time()
        while p.busy():
            assert time.time() - t0 < 40, p.log.events[-6:]
            await asyncio.sleep(0.01)
            for ev in p.log.events[seen:]:
                seen += 1
                if ev["type"] == "ask":
                    p.answer(ev["id"], w["answers"].pop(0) if w["answers"] else False)
                if hook:
                    hook(p, ev)
        return p, p.log.events
    return asyncio.run(run())


def _of(evs, kind):
    return [e for e in evs if e["type"] == kind]


def _asked_of_model(w, i=-1):
    return "\n".join(m["content"] for m in w["sent"][i]["messages"])


def test_lines_are_done_where_the_model_points(world):
    world["replies"] = ['click "File menu" 500 250\ntype "hello"\npress ctrl+s', 'done "Saved."']
    p, evs = _go(world)
    log = world["screen"].log
    (x, y), = {m[1:] for m in log if m[0] == "move"}
    assert abs(x - 1000) < 8 and abs(y - 250) < 8, log
    assert [a for a in log if a[0] != "move"] == [("button", "left", True), ("button", "left", False), ("text", "hello"), ("key", "ctrl", True),
                                                  ("key", "s", True), ("key", "s", False), ("key", "ctrl", False)]
    later = world["sent"][1]["messages"]  # from the second step on, the picture and the words go together
    assert len(later) == 2 and later[1]["images"] and "do it" in later[1]["content"]
    assert [e["label"] for e in _of(evs, "action")] == ["Click File menu", "Type “hello”", "Press ctrl+s"]
    end, = _of(evs, "end")
    assert (end["outcome"], end["summary"], end["steps"]) == ("done", "Saved.", 2) and "instant" not in end
    m = world["sent"][0]["messages"]
    assert m[-2]["images"] and "do it" in m[-1]["content"] and m[0]["content"] == pilot_mod.instructions("desktop") and "320x160" not in _asked_of_model(world)


def test_sending_waits_for_your_ok_and_no_means_no(world):
    world["replies"] = ['click "Send button" 900 900', 'done "Didn\'t send."']
    world["answers"] = [False]
    p, evs = _go(world)
    ask, = _of(evs, "ask")
    assert "Send button" in ask["text"] and ("button", "left", True) not in world["screen"].log
    assert not p.marks["desktop"]  # the circle around it is gone again
    world.update(replies=['click "Send button" 900 900', 'done "Sent."'], sent=[], answers=[True])
    p, evs = _go(world)
    assert ("button", "left", True) in world["screen"].log and _of(evs, "end")[0]["outcome"] == "done"


def test_moving_the_mouse_pauses_it_and_resume_carries_on(world):
    world["replies"] = ['click "File menu" 100 100\nwait 3000\nclick "wrong" 800 800', 'click "Open" 200 200', 'done "ok"']
    state = {"paused": 0}

    def hook(p, ev):
        if ev["type"] == "action" and ev["name"] == "wait":
            world["screen"].moved_at = time.time() + 0.01  # you grab the mouse right after the first click
        if ev["type"] == "status" and ev["state"] == "paused":
            state["paused"] += 1
            world["screen"].moved_at = None
            asyncio.get_running_loop().call_later(0.05, p.do_resume)
    p, evs = _go(world, hook=hook)
    assert state["paused"] == 1 and _of(evs, "end")[0]["outcome"] == "done"
    assert [e["label"] for e in _of(evs, "action")] == ["Click File menu", "Wait 3 s", "Click Open"]
    assert "Carry on from what the screen shows now" in _asked_of_model(world, 1) and "File menu" in _asked_of_model(world, 1)


def test_stop_ends_it_and_lets_go_of_what_it_held(world):
    world["replies"] = ["hold shift\nwait 5000"] * 5

    def hook(p, ev):
        if ev["type"] == "action" and ev["name"] == "wait":
            p.stop()
    t0 = time.time()
    p, evs = _go(world, hook=hook)
    assert _of(evs, "end")[0]["outcome"] == "stopped" and time.time() - t0 < 6
    assert [a for a in world["screen"].log if a[0] == "key"] == [("key", "shift", True), ("key", "shift", False)]


def test_every_step_mode_asks_before_each_action(world, monkeypatch):
    monkeypatch.setitem(config.OVERRIDES, "computer_confirm", "every")
    world["replies"] = ['click "Name field" 100 100\ntype "hello"', 'done "ok"']
    world["answers"] = [True, True]
    p, evs = _go(world)
    assert ["Name field" in e["text"] or "hello" in e["text"] for e in _of(evs, "ask")] == [True, True]
    assert ("text", "hello") in world["screen"].log and _of(evs, "end")[0]["outcome"] == "done"


def test_messages_while_it_works_reach_the_model(world, monkeypatch):
    monkeypatch.setitem(config.OVERRIDES, "computer_instructions", "Always say hello first.")
    world["replies"] = ["wait 3000", 'done "ok"']

    def hook(p, ev):
        if ev["type"] == "action" and ev["name"] == "wait":
            p.say("use the blue one")
    p, evs = _go(world, hook=hook)
    assert "use the blue one" not in _asked_of_model(world, 0) and "use the blue one" in _asked_of_model(world, 1)
    assert "Always say hello first." in _asked_of_model(world, 0) and _of(evs, "end")[0]["outcome"] == "done"


def test_what_you_add_joins_the_task_without_stopping_it(world):
    """"Make a house" ... "and a tree": the lines on their way are finished, and the tree comes next."""
    world["replies"] = ['click "one" 100 100\nclick "two" 200 100\nwait 400\nclick "three" 300 100\ndone "House."',
                        'click "tree" 400 100\ndone "Tree."']

    def hook(p, ev):
        if ev["type"] == "action" and ev["label"] == "Click one":
            p.say("and a tree")
    p, evs = _go(world, "make a house", hook=hook)
    assert [e["label"] for e in _of(evs, "action") if e["name"] == "click"] == ["Click one", "Click two", "Click three", "Click tree"]
    assert all(e["ok"] for e in _of(evs, "action_done")) and len(world["sent"]) == 2
    asked = _asked_of_model(world, 1)
    assert "While you worked the user added: and a tree" in asked and "Task: and a tree\n(Finished just before" in asked
    assert [e["outcome"] for e in _of(evs, "end")] == ["done"] and not p.inbox and not p.adding


def test_a_change_of_mind_stops_what_its_doing(world):
    world["replies"] = ['wait 3000\nclick "red" 100 100', 'click "blue" 200 100\ndone "Blue."']

    def hook(p, ev):
        if ev["type"] == "action" and ev["name"] == "wait":
            p.say("no, make it blue")
    t0 = time.time()
    p, evs = _go(world, "make it red", hook=hook)
    assert [e["label"] for e in _of(evs, "action") if e["name"] == "click"] == ["Click blue"]
    assert "no, make it blue" in _asked_of_model(world, 1) and time.time() - t0 < 8


@pytest.mark.parametrize("after", [0, 0.05, 0.3])
def test_what_you_say_as_it_finishes_is_never_lost(world, after):
    """Said in the last moments: it joins this task or becomes the next one, whichever, but once."""
    world["replies"] = ['click "one" 100 100\ndone "One."'] + ['click "two" 200 100\ndone "Two."', 'done "ok"', 'done "ok"']

    async def run():
        p = Pilot()
        await p.start("do one")
        said, quiet = False, time.time()
        while time.time() - quiet < 1.2:
            await asyncio.sleep(0.005)
            if not said and _of(p.log.events, "action_done"):
                said = True
                await asyncio.sleep(after)
                await (p.start("do two") if not p.busy() else asyncio.sleep(0, p.say("do two")))
            if p.busy():
                quiet = time.time()
        return p.log.events
    evs = asyncio.run(run())
    assert [e["label"] for e in _of(evs, "action")].count("Click two") == 1, evs
    assert any("do two" in _asked_of_model(world, i) for i in range(len(world["sent"])))


def test_the_screen_is_read_before_you_ask(world):
    """While you talk the model reads the instructions and the screen: the task's request starts with exactly that."""
    world["replies"] = ["x", 'done "ok"']

    async def run():
        p = Pilot()
        p.attend("desktop", 3)
        for _ in range(300):
            await asyncio.sleep(0.01)
            if world["sent"] and p.door.read:
                break
        n = len(world["sent"])
        await asyncio.sleep(0.8)  # nothing changes: it isn't read again
        assert n == len(world["sent"]) == 1
        await p.start("do it")
        while p.busy():
            await asyncio.sleep(0.01)
        p.attend_until = 0
    asyncio.run(run())
    ahead, asked = world["sent"][0], world["sent"][1]
    assert ahead["messages"][:2] == asked["messages"][:2] and ahead["messages"][1]["images"]
    assert len(asked["messages"]) == 3 and asked["messages"][2]["content"].startswith("Task: do it")
    assert ahead["options"]["num_predict"] == 1 and ahead["options"]["num_batch"] == asked["options"]["num_batch"] == pilot_mod.BATCH


@pytest.fixture
def watcher(world, monkeypatch):
    """The same with a model that was taught video. `replies` are for what it's asked: how many frames it reads ahead
    depends on how fast this computer is."""
    asked = []

    async def show(name):
        return {"tools": True, "vision": True, "thinking": False, "context_max": 32768, "family": "qwen4exp"}

    async def chat_stream(payload):
        world["sent"].append(payload)
        text = "x"
        if payload["options"].get("num_predict") != 1:
            asked.append(payload)
            text = world["replies"][len(asked) - 1] if len(asked) <= len(world["replies"]) else 'done "ran out of script"'
        for ev in _lines(text):
            yield ev
    monkeypatch.setattr(ollama, "show", show)
    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    return world


def _video(payload):
    return [m for m in payload["messages"] if m.get("images")]


async def _until(ok, seconds=5):
    t0 = time.time()
    while not ok():
        assert time.time() - t0 < seconds
        await asyncio.sleep(0.01)


async def _done(p):
    await _until(lambda: not p.busy(), 30)


def test_it_watches_the_screen_as_video(watcher):
    """What happens before you ask is in the video; every request starts with the last one's frames, so only new ones are read."""
    w, scr = watcher, watcher["screen"]
    w["replies"] = ['click "OK" 500 500', 'done "ok"']

    async def run():
        p = Pilot()
        p.attend("desktop", 8)
        await _until(lambda: p.door.used >= 0 and w["sent"])
        scr.log.append("you did something")  # the picture changes
        n = len(w["sent"])
        await _until(lambda: len(w["sent"]) > n)
        await asyncio.sleep(0.8)
        ahead = len(w["sent"])
        await p.start("do it")
        await _done(p)
        p.attend_until = 0
        return ahead
    n = asyncio.run(run())
    asked = [s for s in w["sent"][n:] if s["options"]["num_predict"] > 1]
    assert len(asked) == 2 and all(s["options"]["num_ctx"] and s["options"]["num_batch"] == pilot_mod.BATCH for s in w["sent"])  # or Ollama reloads it
    before = _video(w["sent"][n - 1])
    assert len(before) >= 2 and _video(asked[0]) == before  # nothing new to read but the words
    assert not asked[0]["messages"][-1].get("images") and asked[0]["messages"][-1]["content"].startswith("Task: do it")
    after = _video(asked[1])
    assert after[:len(before)] == before and len(after) > len(before)
    assert after[-1]["content"].endswith("You did: Click OK. The screen now:")  # and no pixel positions: it would mix them with its own
    assert "captured at" not in asked[1]["messages"][-1]["content"] and "live video" in asked[1]["messages"][0]["content"]


def _size(b64):
    import base64
    return Image.open(io.BytesIO(base64.b64decode(b64))).size


def test_frames_are_square_and_clicks_land_where_they_should(watcher):
    """On a wide screen the model measured both ways by the width and missed nearly everything (1 of 10)."""
    w, scr = watcher, watcher["screen"]
    scr.size = (4096, 1440)
    scr.frame = lambda fresh=0.0: asyncio.sleep(0, _jpeg(4096, 1440, len(scr.log)))
    w["replies"] = ['click "OK" 250 750', 'done "ok"']
    _go(w)
    assert all(_size(m["images"][0]) == (1152, 1152) for s in w["sent"] for m in _video(s))
    x, y = [e for e in scr.log if e[0] == "move"][-1][1:]
    assert abs(x - 1024) < 5 and abs(y - 1080) < 5


def test_a_wide_screen_is_square_for_pictures_too_and_a_usual_one_isnt(world):
    scr = world["screen"]
    for size, want in (((4096, 1440), (1280, 1280)), ((1920, 1080), (1280, 720))):
        world["sent"].clear()
        scr.size, scr.log = size, []
        scr.frame = lambda fresh=0.0, size=size: asyncio.sleep(0, _jpeg(*size, len(scr.log)))
        world["replies"] = ['done "ok"']
        _go(world)
        assert _size(_video(world["sent"][0])[0]["images"][0]) == want


def test_simple_things_need_no_model(watcher, monkeypatch):
    monkeypatch.setattr(ollama, "list_models", lambda: asyncio.sleep(0, []))
    _, evs = _go(watcher, "open Notes")
    assert ("open", "Notes") in watcher["screen"].log and _of(evs, "end")[-1]["outcome"] == "done"


def test_it_watches_while_it_waits(watcher, monkeypatch):
    monkeypatch.setattr(pilot_mod, "GLANCE", 0.2)
    w, scr = watcher, watcher["screen"]
    w["replies"] = ["wait 1500", 'done "ok"']

    def hook(p, ev):
        if ev["type"] == "action":
            asyncio.get_running_loop().call_later(0.3, scr.log.append, "a page is loading")
    _go(w, hook=hook)
    assert any(s["options"]["num_predict"] == 1 for s in w["sent"])
    assert [s for s in w["sent"] if s["options"]["num_predict"] > 1][1:]


def test_pictures_when_you_say_so_or_the_model_cant_watch(watcher, monkeypatch):
    monkeypatch.setitem(config.OVERRIDES, "computer_sees", "pictures")
    watcher["replies"] = ['click "OK" 500 500', 'done "ok"']
    _go(watcher)
    assert [len(_video(s)) for s in watcher["sent"]] == [1, 1] and watcher["sent"][1]["messages"][-1]["images"]
    from prism.computer.video import can_watch
    assert can_watch({"family": "qwen35"}) and not can_watch({"family": "gemma4"}) and not can_watch({})


def test_the_video_starts_over_when_the_model_forgot_it(watcher, monkeypatch):
    """Someone chatted with the model meanwhile: sending every old frame again would take seconds."""
    from prism.computer.engine import ModelDoor
    d = ModelDoor(None)
    d.live, d.system = True, "Rules."
    fields = {"model": "vis", "options": {"num_ctx": 16384}}

    async def run():
        for i in range(3):
            await d.read_ahead(_jpeg(n=i), fields)
        assert [len(_video(s)) for s in watcher["sent"]] == [1, 2, 3]
        monkeypatch.setattr(ollama, "used", ollama.used + 1)
        await d.read_ahead(_jpeg(n=4), fields)
        assert len(_video(watcher["sent"][-1])) == 1
        for i in range(5, 200):
            await d.read_ahead(_jpeg(1280, 720, i), fields)
        sizes = [len(_video(s)) for s in watcher["sent"][5:]]
        assert max(sizes) <= 12 and min(sizes[3:]) >= 3  # it never outgrows the context, and keeps the last frames
    asyncio.run(run())


def test_a_closed_practice_screen_doesnt_keep_anyone_waiting():
    """A screenshot asked for as the browser closed waited 10 s for an answer, and the next task with it."""
    from prism.tools.testing import CDP

    class Gone:
        async def send(self, _):
            pass

        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.sleep(0.05)
            raise StopAsyncIteration

    async def run():
        t0 = time.time()
        with pytest.raises(ConnectionError):
            await CDP(Gone()).send("Page.captureScreenshot", timeout=5)
        assert time.time() - t0 < 1
    asyncio.run(run())


def test_the_bars_own_movement_isnt_the_screen_changing(world, monkeypatch):
    """Its orb never stands still: with the bar showing, the screen was never read ahead."""
    monkeypatch.setenv("PRISM_PORT", "1")
    world["replies"] = ["x", 'done "ok"']
    n = {"i": 0}

    async def frame(fresh=0.0):
        n["i"] += 1
        im = Image.new("RGB", (1280, 720), "white")
        im.paste(("red", "blue", "green")[n["i"] % 3], (560, 5, 720, 80))
        out = __import__("io").BytesIO()
        im.save(out, "JPEG")
        return out.getvalue()
    world["screen"].frame, world["screen"].size = frame, (1280, 720)

    async def run():
        p = Pilot()
        p.attend("desktop", 3)
        for _ in range(300):
            await asyncio.sleep(0.01)
            if p.door.read:
                break
        await p.start("do it")
        while p.busy():
            await asyncio.sleep(0.01)
        p.attend_until = 0
    asyncio.run(run())
    ahead, asked = world["sent"][0], world["sent"][1]
    assert ahead["options"]["num_predict"] == 1 and ahead["messages"][1]["images"] == asked["messages"][1]["images"]
    a, b, c = Image.new("RGB", (1280, 720), "white"), Image.new("RGB", (1280, 720), "white"), Image.new("RGB", (1280, 720), "white")
    b.paste("red", (560, 5, 720, 80))
    c.paste("red", (100, 5, 160, 80))  # beside the bar it does count
    jpg = []
    for im in (a, b, c):
        out = __import__("io").BytesIO()
        im.save(out, "JPEG")
        jpg.append(out.getvalue())
    small, size, gray, _, spot = pilot_mod._look(jpg[0], 1280, ())
    last = (small, gray, size, spot)
    assert pilot_mod._look(jpg[1], 1280, last, bar=True)[3] is None and pilot_mod._look(jpg[1], 1280, last)[3]
    assert pilot_mod._look(jpg[2], 1280, last, bar=True)[3]


def test_everything_asks_for_the_batch_a_model_is_loaded_with(monkeypatch):
    """Otherwise Ollama loads it again each time chat, a borrower and the Computer tab take turns."""
    import json
    monkeypatch.setattr(ollama, "BATCH", {"vis": 1024})
    got = json.loads(ollama.same_batch(b'{"model": "vis", "options": {"num_ctx": 8192}}'))
    assert got["options"] == {"num_ctx": 8192, "num_batch": 1024}
    assert ollama.same_batch(b'{"model": "other"}') == b'{"model": "other"}' and ollama.same_batch(b"[1]") == b"[1]"
    assert json.loads(ollama.same_batch(b'{"model": "vis", "options": {"num_batch": 64}}'))["options"]["num_batch"] == 64


def test_a_drawing_carries_on_over_its_own_strokes():
    from freefall.commands import parse_line
    from freefall.server.dispatch import stale
    from PIL import ImageDraw

    def frame(paint, t):
        im = Image.new("RGB", (640, 360), "white")
        paint(ImageDraw.Draw(im))
        out = __import__("io").BytesIO()
        im.save(out, "JPEG")
        return type("F", (), {"jpeg": out.getvalue(), "width": 640, "height": 360, "t": t, "meta": {}})()
    before = frame(lambda d: d.rectangle((90, 20, 150, 40), fill="blue"), 0)
    drawn = frame(lambda d: (d.rectangle((90, 20, 150, 40), outline="gray"), d.line((100, 200, 300, 200), fill="black", width=4)), 3)
    dialog = frame(lambda d: d.rectangle((60, 10, 500, 300), fill="navy"), 3)
    tool, line = (parse_line(x, width=640, height=360) for x in ('click "Line tool" 120 30', "drag 100 200 100 300"))
    assert stale(tool, before, drawn, 3) and not stale(tool, before, drawn, 3, strokes=2)  # the tool only went out
    assert not stale(line, before, drawn, 3, strokes=2) and stale(line, before, drawn, 3)
    assert stale(tool, before, dialog, 3, strokes=2)  # something came up over it


def test_a_click_that_forgets_its_quotes_still_counts():
    from freefall.commands import parse_line
    c = parse_line("click inside the door 500 750", width=1000, height=1000)
    assert (c.args["x"], c.args["y"], c.args["target"]) == (500, 750, "inside the door")
    assert parse_line("Click the button at 5 6", width=1000, height=1000) is None  # a sentence


@pytest.mark.parametrize("after", [0, 0.004, 0.015, 0.04, 0.1])
def test_what_you_add_while_it_starts_again_isnt_lost(world, after):
    """The moment after Resume, the old request may be on its way already."""
    world["replies"] = ["wait 3000"] + ["wait 300"] * 8
    state = {"done": False}

    def hook(p, ev):
        if ev["type"] == "action" and ev["name"] == "wait" and not state["done"]:
            state["done"] = True
            p.pause()
            p.do_resume()
            asyncio.get_running_loop().call_later(after, p.say, "also add butter")
            asyncio.get_running_loop().call_later(after + 1.5, p.stop)
    p, evs = _go(world, hook=hook)
    assert "also add butter" in _asked_of_model(world) and _of(evs, "end")[0]["outcome"] == "stopped"


def test_what_you_add_before_the_first_look_is_part_of_the_task(world, monkeypatch):
    """After Resume, Freefall waits for a new picture (up to a second on a slow computer). What you say in
    that time belongs to the task, not after it."""
    world["replies"] = ["wait 3000", 'click "bread" 100 100\ndone "ok"', 'done "ok"']
    hold = {"until": 0.0, "added": False}
    real = Pilot._frame

    async def late(self, screen, side, force=False):
        if time.time() >= hold["until"]:
            await real(self, screen, side, force or hold["until"] > 0)
    monkeypatch.setattr(Pilot, "_frame", late)

    def hook(p, ev):
        if ev["type"] == "action" and ev["name"] == "wait" and not hold["added"]:
            hold.update(until=time.time() + 0.8, added=True)
            p.pause()
            p.do_resume()
            asyncio.get_running_loop().call_later(0.4, p.say, "also add butter")
    p, evs = _go(world, "write bread", hook=hook)
    asked = _asked_of_model(world, 1)
    assert "also add butter" in asked and "While you worked" not in asked and len(world["sent"]) == 2


def test_a_second_task_remembers_the_first(world):
    world["replies"] = ['type "milk"', 'done "Wrote milk."', 'done "ok"']

    async def run():
        p = Pilot()
        for t in ("write milk", "now add eggs"):
            await p.start(t)
            await p.task
    asyncio.run(run())
    assert "now add eggs" in _asked_of_model(world, 2) and "write milk" in _asked_of_model(world, 2)


def test_it_draws_on_the_screen(world, monkeypatch):
    monkeypatch.setitem(config.OVERRIDES, "computer_confirm", "every")  # drawing never needs your OK, even then
    world["replies"] = ['box 100 200 300 100 "Notes"\narrow 400 200 260 480\nanswer "It is over **here**."', 'done "Shown."']
    p, evs = _go(world)
    assert not _of(evs, "ask") and not [a for a in world["screen"].log if a[0] == "button"]
    marks = [e["mark"] for e in _of(evs, "mark")]
    assert [m["kind"] for m in marks] == ["box", "note", "arrow"] and marks[1]["text"] == "Notes"
    assert all(abs(a - b) < 9 for a, b in zip(marks[0]["at"] + marks[0]["to"], (100, 200, 400, 300))), marks[0]
    assert "over **here**" in "".join(e["text"] for e in _of(evs, "text"))

    async def clear_all():
        n = p.clear_marks("desktop")
        await asyncio.sleep(0)
        return n
    assert asyncio.run(clear_all()) == 3 and not p.marks["desktop"]


def test_it_says_what_its_doing_out_loud(world, monkeypatch):
    from prism.computer import speak
    said = []
    monkeypatch.setattr(speak, "_speak", said.append)
    monkeypatch.setattr(speak, "spoken", [])
    monkeypatch.setattr(speak, "_last", ("", 0.0))
    speak.on_event({"type": "end", "outcome": "done", "summary": "Done it."})
    assert said == []  # the voice is off unless you turn it on
    monkeypatch.setitem(config.OVERRIDES, "computer_voice", "system")
    world["replies"] = ['say "Opening **Notes** to write it down."\nopen "notes"', 'done "Wrote 2 × 3 = 6 in Notes."']
    _go(world)
    assert said == ["Opening Notes to write it down.", "Done. Wrote 2 times 3 equals 6 in Notes."], said
    assert speak.tidy("See https://example.com/a/b?c=1 now") == "See example.com now"
    assert speak.tidy("One. Two. " + "word " * 80).endswith("Two.")


def test_only_one_agent_at_a_time(world):
    """Another Freefall is using this computer: it says so and touches nothing."""
    from freefall.safety import acting
    world["replies"] = ['click "a" 10 10', 'done "ok"']
    with acting.acting():
        p, evs = _go(world)
    end, = _of(evs, "end")
    assert end["outcome"] == "failed" and "Another Freefall agent" in end["summary"] and not world["screen"].log, end


def test_no_model_that_can_see(world, monkeypatch):
    async def show(name):
        return {"tools": True, "vision": False}
    monkeypatch.setattr(ollama, "show", show)
    p, evs = _go(world)
    end, = _of(evs, "end")
    assert end["outcome"] == "failed" and "see pictures" in end["summary"]


def test_it_gives_up_after_the_most_steps_you_allow(world, monkeypatch):
    monkeypatch.setitem(config.OVERRIDES, "computer_max_steps", 2)
    world["replies"] = [f'click "thing {i}" {i}00 100' for i in range(1, 6)]
    p, evs = _go(world)
    assert _of(evs, "end")[0]["outcome"] == "limit" and len(world["sent"]) == 2


def test_simple_things_happen_without_the_model(world):
    world["screen"].pointer = (500, 250)
    p, evs = _go(world, "scroll down")
    assert not world["sent"] and any(a[0] == "scroll" and a[2] > 0 for a in world["screen"].log)
    end, = _of(evs, "end")
    assert end["outcome"] == "done" and end["instant"] and end["steps"] == 1
    p, evs = _go(world, "open notes")
    assert not world["sent"] and any(a[0] == "open" and a[1].lower() == "notes" for a in world["screen"].log)


@pytest.mark.parametrize("app,title,name", [
    ("org.mozilla.firefox", "News", "firefox"), ("google-chrome", "News", "google chrome"), ("brave-browser", "News", "brave browser"),
    ("", "News - Google Chrome", "Google Chrome"), ("org.kde.kate", "firefox.txt", None), ("", "Firefox tips - Notepad", None),
])
def test_browsers_are_recognised(app, title, name):
    assert pilot_mod.browser_name({"app": app, "title": title}) == name


def test_go_back_needs_no_model_in_a_browser(world, monkeypatch):
    async def state():
        return {"cursor": [5, 5], "user_moved_ago": None, "stop_ago": None, "windows": [{"id": "1", "title": "News", "app": "org.mozilla.firefox", "active": True}]}
    monkeypatch.setattr(world["screen"], "state", state)
    p, evs = _go(world, "go back")
    assert not world["sent"] and _of(evs, "end")[0]["outcome"] == "done", evs
    assert ("key", "alt", True) in world["screen"].log and ("key", "left", True) in world["screen"].log


@pytest.mark.parametrize("reply,clicked,outcome", [("Yes.", True, "done"), ("no", False, None), ("Stop!", False, "stopped"), ("never mind", False, "stopped")])
def test_you_can_answer_and_stop_by_saying_so(world, reply, clicked, outcome):
    world["replies"] = ['click "Send button" 10 10', 'done "ok"']

    async def run():
        p = Pilot()
        await p.start("send it")
        told = False
        while p.busy():
            await asyncio.sleep(0.01)
            if p.pending and not told:
                told = True
                await p.start(reply)
        return p.log.events
    evs = asyncio.run(run())
    assert (("button", "left", True) in world["screen"].log) == clicked
    assert outcome in (None, _of(evs, "end")[0]["outcome"])


def test_saying_stop_with_nothing_running_does_nothing(world):
    p, evs = _go(world, "stop")
    assert not evs and not world["sent"]


@pytest.mark.parametrize("mode", ["risky", "never"])
@pytest.mark.parametrize("text", ["sudo rm -rf /home", "dd if=a of=/dev/sda", "mkfs.ext4 /dev/sdb"])
def test_typing_something_that_wrecks_a_computer_is_never_just_done(world, monkeypatch, mode, text):
    monkeypatch.setitem(config.OVERRIDES, "computer_confirm", mode)
    world["replies"] = [f'type "{text}\\n"', 'done "ok"']
    p, evs = _go(world)  # if it asks, the answer is no
    assert not [x for x in world["screen"].log if x[0] == "text"]
    assert _of(evs, "end")[0]["outcome"] == "stopped" and "so I stopped there" in _of(evs, "end")[0]["summary"]


def test_your_keys_stay_out_of_the_engine(world, monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "hf_secret")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    seen, real = {}, subprocess.Popen

    def popen(*a, **k):
        seen.update(k.get("env") or {})
        return real(*a, **k)
    monkeypatch.setattr(engine_mod.subprocess, "Popen", popen)
    world["replies"] = ['done "ok"']
    _go(world)
    assert seen["FREEFALL_OWNER_TOKEN"] and "secret" not in str(seen)


# ---------------------------------------------------------------- Prism's changes to Freefall

def test_a_click_can_name_its_target():
    from freefall.commands import parse_all
    a, b, c = parse_all('click "Say \\"hi\\"" 500 500 right\ndouble "Notes icon" 100 100\nclick 5 5', width=1000, height=500, space="norm1000")
    assert (a.args["target"], a.args["x"], a.args["y"], a.args["button"]) == ('Say "hi"', 500, 250, "right")
    assert a.raw == 'click "Say \\"hi\\"" 500 250 right' and b.args["target"] == "Notes icon" and "target" not in c.args


def test_the_pointer_isnt_the_screen_changing():
    from types import SimpleNamespace as NS
    from freefall.commands import parse_line
    from freefall.server.dispatch import stale

    def frame(at, dot=None, t=0.0):
        img = Image.new("RGB", (640, 360), (240, 240, 240))
        img.paste((40, 40, 40), (180, 140, 220, 160))
        if dot:
            img.paste((200, 30, 30), dot)
        out = io.BytesIO()
        img.save(out, "JPEG")
        return NS(jpeg=computer.draw_pointer(out.getvalue(), at), width=640, height=360, t=t, meta={"pointer": [*at, 24]})
    click = parse_line('click "Key" 200 150', width=640, height=360)
    before = frame((400, 300))
    assert not stale(click, before, frame((200, 150)), 5) and not stale(click, frame((200, 150)), frame((400, 300)), 5)
    assert stale(click, before, frame((200, 150), dot=(150, 100, 260, 200)), 5)  # something else is there now
    assert stale(click, before, frame((400, 300), dot=(195, 145, 215, 155)), 5)
    a = pilot_mod._look(before.jpeg, 640, (), (400 / 640, 300 / 360), 640)
    b = pilot_mod._look(frame((200, 150)).jpeg, 640, (a[0], a[2], a[1], a[4]), (200 / 640, 150 / 360), 640)
    c = pilot_mod._look(frame((200, 150), dot=(500, 50, 560, 80)).jpeg, 640, (a[0], a[2], a[1], a[4]), (200 / 640, 150 / 360), 640)
    assert b[3] is None and c[3][0] in range(490, 505) and c[3][2] in range(56, 76)


def test_old_speed_names_still_work(world, monkeypatch):
    assert pilot_mod.SPEEDS["slow"] == pilot_mod.SPEEDS["deliberate"] and pilot_mod.SPEEDS["normal"] == pilot_mod.SPEEDS["balanced"]


# ---------------------------------------------------------------- the practice screen, for real

def _browser():
    from prism.tools.testing import find_browser
    return find_browser()


@pytest.mark.skipif(not _browser(), reason="needs a Chromium-based browser")
def test_practice_screen_takes_real_clicks_and_typing():
    from prism.computer.practice import PracticeScreen

    async def go():
        s = PracticeScreen()
        await s.connect()
        try:
            img = Image.open(io.BytesIO(await s.frame()))
            assert img.size == (1280, 720)
            icon = await s.eval("(() => { const r = document.querySelector('.icon[data-app=notes]').getBoundingClientRect();"
                                " return [r.left + r.width / 2, r.top + r.height / 2]; })()")
            await s.glide(*icon, 0.1)
            await s.click(count=2)  # double-click opens it
            await asyncio.sleep(0.2)
            box = await s.eval("(() => { const r = document.getElementById('note').getBoundingClientRect(); return [r.left + 20, r.top + 20]; })()")
            await s.glide(*box, 0)
            await s.click()
            await s.type_text("Buy milk ✓")
            await s.press(computer.parse_keys("ctrl+a"))
            save = await s.eval("(() => { const r = document.getElementById('save').getBoundingClientRect(); return [r.left + 10, r.top + 10]; })()")
            await s.glide(*save, 0)
            await s.click()
            st = await s.page_state()
            assert st["opened"] == ["notes"] and st["notes"] == ["Buy milk ✓"]
            assert any(w["title"] == "Notes" for w in (await s.state())["windows"])
            assert (await s.open("calculator")).startswith("started")
            with pytest.raises(computer.ScreenError):
                await s.open("Photoshop")
            # a live view that goes away mid-picture cancels its request: the screen must keep working after that
            for _ in range(3):
                t = asyncio.ensure_future(s.frame())
                await asyncio.sleep(0.005)
                t.cancel()
                await asyncio.gather(t, return_exceptions=True)
            await asyncio.sleep(0.5)
            assert len(await asyncio.wait_for(s.frame(), 8)) > 1000
            assert (await s.page_state())["opened"] == ["notes", "calc"]
        finally:
            await s.disconnect()
    asyncio.run(go())


def test_the_linux_screen_helper_compiles():
    py_compile.compile(str(ROOT / "engines" / "screen_portal.py"), doraise=True)
    py_compile.compile(str(ROOT / "engines" / "screen_overlay.py"), doraise=True)
    py_compile.compile(str(ROOT / "prism" / "computer" / "overlay_win.py"), doraise=True)


def test_the_windows_bar_reads_shortcuts():
    from prism.computer.overlay_win import hotkey
    assert hotkey("Ctrl+Space") == (2, 0x20)
    assert hotkey("ctrl+alt+p") == (3, ord("P"))
    assert hotkey("Win+F2") == (8, 0x71)
    assert hotkey("") is None and hotkey("ctrl+nope") is None


# ---------------------------------------------------------------- Windows: the real desktop

WIN_APP = r'''
import sys, tkinter as tk
out, log = sys.argv[1], sys.argv[2]
def note(what):
    with open(log, "a", encoding="utf-8") as f:
        f.write(what + "\n")
root = tk.Tk(); root.title("Prism input test"); root.geometry("420x220+120+120"); root.configure(bg="#ff0000")
e = tk.Entry(root, font=("Segoe UI", 14)); e.place(x=20, y=20, width=380, height=36)
def done(_=None):
    open(out, "w", encoding="utf-8").write(e.get()); root.after(200, root.destroy)
e.bind("<Return>", done)
root.bind_all("<Button-1>", lambda ev: note(f"click {ev.x_root},{ev.y_root} on {ev.widget}"), add="+")
root.bind_all("<Key>", lambda ev: note(f"key {ev.keysym!r} {ev.char!r} on {ev.widget}, focus {root.focus_get()}"), add="+")
root.bind_all("<FocusIn>", lambda ev: note(f"focus in {ev.widget}"), add="+")
root.after(200, lambda: (root.lift(), root.focus_force(), note(f"up at {root.winfo_rootx()},{root.winfo_rooty()}")))
root.after(30000, root.destroy)
root.mainloop()
'''


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_windows_desktop_types_into_a_real_window(tmp_path):
    from prism.computer.windows import WindowsScreen
    app = tmp_path / "app.py"
    app.write_text(WIN_APP, encoding="utf-8")
    out, log = tmp_path / "typed.txt", tmp_path / "events.txt"
    proc = subprocess.Popen([sys.executable, str(app), str(out), str(log)])

    async def go():
        s = WindowsScreen()
        await s.connect()
        try:
            for _ in range(50):
                wins = (await s.state())["windows"]
                win = next((w for w in wins if w["title"] == "Prism input test"), None)
                if win:
                    break
                await asyncio.sleep(0.2)
            assert win, f"the test window didn't appear: {[w['title'] for w in wins]}"
            focused = await s.focus(win["id"])
            await asyncio.sleep(0.4)
            active = next(w for w in (await s.state())["windows"] if w["id"] == win["id"])["active"]
            img = Image.open(io.BytesIO(await s.frame()))
            assert img.size == tuple(s.size)
            r, g, b = img.convert("RGB").getpixel((win["x"] + 210, win["y"] + win["h"] - 40))
            assert r > 200 and g < 60 and b < 60, (r, g, b)  # the window's red background is on screen
            await s.glide(win["x"] + 200, win["y"] + 60, 0.2)  # into the text box (below the title bar)
            await s.click()
            await asyncio.sleep(0.2)
            await s.type_text("héllo wörld ✓")
            await s.press(["enter"])
            for _ in range(30):
                if out.exists():
                    break
                await asyncio.sleep(0.2)
            seen = log.read_text(encoding="utf-8") if log.exists() else "(nothing)"
            why = f"focus() said {focused}, in front: {active}. The window saw:\n{seen}\nwindow {win}, pointer {(await s.state())['cursor']}"
            assert out.exists(), "Enter never reached the text box. " + why
            assert out.read_text(encoding="utf-8") == "héllo wörld ✓", why
            assert focused and active, why
        finally:
            await s.disconnect()
    try:
        asyncio.run(go())
    finally:
        proc.kill()


# a stand-in for Prism, for the Windows bar: its state, three drawings and the event stream
BAR_EVENTS = [
    {"type": "status", "state": "running", "kind": "desktop", "task": "Testing the bar", "seq": 0, "run": "r1"},
    {"type": "mark", "kind": "desktop", "seq": 1, "run": "r1",
     "mark": {"id": "m1", "kind": "note", "at": [500, 500], "text": "Hello from Prism", "color": "red", "size": "l"}},
    {"type": "mark", "kind": "desktop", "seq": 2, "run": "r1", "mark": {"id": "m2", "kind": "checklist", "at": [100, 600],
     "title": "Plan", "items": [{"text": "One", "done": True}, {"text": "Two", "done": False}]}},
    {"type": "mark", "kind": "desktop", "seq": 3, "run": "r1",
     "mark": {"id": "m3", "kind": "arrow", "at": [300, 300], "to": [400, 400], "color": "green"}},
]


def _fake_prism():
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, d):
            b = json.dumps(d).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/api/computer/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    for ev in BAR_EVENTS:
                        self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode())
                        self.wfile.flush()
                    while not self.server.stopping:
                        time.sleep(0.3)
                except OSError:
                    pass
                return
            self._json({"/api/computer": {"pilot": {"state": "idle", "kind": "desktop", "run": "r1", "events": 0}},
                        "/api/computer/marks": {"marks": []}, "/api/settings": {"computer_speed": "balanced"},
                        "/api/voice": {"ready": True}, "/api/ping": {"ok": True}}.get(path, {}))

        def do_POST(self):
            path = self.path.split("?")[0]
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.server.posts.append((path, body))
            if path == "/api/voice/transcribe":  # a WAV with sound in it: "you said" this
                self._json({"text": "open the calculator" if body[:4] == b"RIFF" and len(body) > 16000 else ""})
                return
            self._json({"ok": True})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.stopping = False
    srv.posts = []
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_windows_bar_draws_over_the_screen_and_lets_clicks_through(tmp_path):
    import json
    srv = _fake_prism()
    out = tmp_path / "bar.json"
    try:
        r = subprocess.run([sys.executable, "-m", "prism.computer.overlay_win", "--base", f"http://127.0.0.1:{srv.server_port}",
                            "--shortcut", "", "--selftest", str(out)], cwd=ROOT, capture_output=True, text=True, timeout=60)
    finally:
        srv.stopping = True
        srv.shutdown()
    assert out.exists(), r.stdout + r.stderr
    got = json.loads(out.read_text(encoding="utf-8"))
    keep = os.environ.get("PRISM_TEST_ARTIFACTS")
    if keep and Path(str(out) + ".png").exists():
        Path(keep).mkdir(parents=True, exist_ok=True)
        Image.open(str(out) + ".png").save(Path(keep) / "windows-bar.png")
    assert got["mine"] and got["state"] == "running", got
    assert got["marks"] == 3 and got["items"] >= 8, got
    assert got["ink_ex"] & 0x20 and got["ink_ex"] & 0x80000, got  # the drawings: see-through and click-through
    assert got["bar_ex"] & 0x80000 and not got["bar_ex"] & 0x20, got  # the orb: see-through around it, takes clicks
    assert got["under_note"] != got["ink"], got  # a click on a drawing reaches the window underneath
    img = Image.open(str(out) + ".png").convert("RGB")
    W, H = got["size"]
    assert img.size == (W, H), (img.size, got)
    # the note's dark box is on the screen where the model put it, and the pill under the orb at the top
    box = img.crop((W // 2 - 40, H // 2 - 10, W // 2 + 40, H // 2 + 10)).getcolors(10000)
    dark = sum(n for n, (r, g, b) in box if r < 30 and g < 30 and b < 40)
    assert dark > 200, f"no note box at the centre: {sorted(box, reverse=True)[:5]}"
    bx, by, bw, bh = got["bar"]
    top = img.crop((bx, by, bx + bw, by + bh)).getcolors(100000)
    light = sum(n for n, (r, g, b) in top if r > 230 and g > 235 and b > 240)
    assert light > 300, f"no pill at the top: {sorted(top, reverse=True)[:5]}"


def _speech_wav(path, talk=1.5, before=0.3, after=1.6):
    """Something like speech for the listening tests: a wobbling tone between quiet, 16 kHz mono."""
    import math
    import wave
    rate = 16000
    n = int((before + talk + after) * rate)
    frames = bytearray()
    for i in range(n):
        t = i / rate
        on = before <= t < before + talk
        v = 0.3 * math.sin(2 * math.pi * (180 + 40 * math.sin(t * 9)) * t) * (0.6 + 0.4 * math.sin(t * 17)) if on else 0.0005 * math.sin(i)
        frames += int(v * 32767).to_bytes(2, "little", signed=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return path


def test_the_bars_notice_when_you_stop_talking(tmp_path):
    """The rule both bars (and the page) use: send a second after you stop; give up if you never start."""
    import wave
    from prism.computer.ears import Ears

    def run(path):
        ears = Ears()
        with wave.open(str(path)) as w:
            while True:
                chunk = w.readframes(1600) or b"\0" * 3200
                _, done = ears.feed(chunk)
                if done:
                    return ears
    ears = run(_speech_wav(tmp_path / "talk.wav", talk=1.5, before=0.3))
    assert ears.spoke and 2.7 <= ears.t <= 3.2, ears.t  # stopped talking at 1.8 s: sent about 1.1 s later
    with wave.open(__import__("io").BytesIO(ears.wav())) as w:
        assert w.getframerate() == 16000 and w.getnframes() > 16000 * 2
    ears = run(_speech_wav(tmp_path / "quiet.wav", talk=0, before=0, after=0.1))
    assert not ears.spoke and 6.9 <= ears.t <= 7.3, ears.t  # nothing said: gives up after 7 s
    ears = run(_speech_wav(tmp_path / "now.wav", talk=2, before=0))  # talking from the very start
    assert ears.spoke and ears.t < 3.5, ears.t


def test_an_open_microphone_hands_over_one_thing_after_another(tmp_path):
    import wave
    from prism.computer.ears import Ears
    ears, said, t = Ears(keep=True), [], 0.0
    sound = b""
    for talk, after in ((1.2, 1.0), (0.1, 1.0), (0.9, 1.0)):  # the middle one is a knock on the desk
        with wave.open(str(_speech_wav(tmp_path / "p.wav", talk=talk, before=1.0, after=after))) as w:
            sound += w.readframes(w.getnframes())
    for i in range(0, len(sound), 3200):
        _, done = ears.feed(sound[i:i + 3200])
        t += 0.1
        if done:
            with wave.open(__import__("io").BytesIO(ears.wav())) as w:
                said.append((round(t, 1), w.getnframes() / 16000))
            ears.next()
    assert len(said) == 2, said
    assert 2.7 <= said[0][0] <= 3.1 and 1.9 <= said[0][1] <= 2.6, said  # sent 0.7 s after you stop, with its first sound
    for _ in range(200):  # and quiet never ends it
        assert ears.feed(b"\0" * 3200)[1] is False


def test_it_doesnt_take_its_own_voice_for_yours(monkeypatch):
    from prism.computer import speak
    monkeypatch.setattr(speak, "_speak", lambda t: None)
    speak.say("Done. The house is drawn with a red roof.", force=True)
    assert speak.own_words("the house is drawn with a red roof")
    assert not speak.own_words("make the door blue and add a tree")
    assert not speak.own_words("yes") and not speak.own_words("")


@pytest.mark.skipif(os.name != "nt", reason="Windows only (elsewhere its drawings window isn't see-through)")
def test_the_windows_bar_listens_and_sends_what_you_said(tmp_path):
    import json
    srv = _fake_prism()
    out = tmp_path / "bar.json"
    try:
        r = subprocess.run([sys.executable, "-m", "prism.computer.overlay_win", "--base", f"http://127.0.0.1:{srv.server_port}",
                            "--shortcut", "", "--selftest", str(out), "--listen-now", "--mic-file", str(_speech_wav(tmp_path / "s.wav"))],
                           cwd=ROOT, capture_output=True, text=True, timeout=60)
    finally:
        srv.stopping = True
        srv.shutdown()
    assert out.exists(), r.stdout + r.stderr
    got = json.loads(out.read_text(encoding="utf-8"))
    assert got["voice"] and got["heard"] == ["open the calculator"], (got, r.stdout + r.stderr)
    posts = dict((p, b) for p, b in srv.posts)
    assert posts["/api/voice/transcribe"][:4] == b"RIFF"
    assert json.loads(posts["/api/computer/task"]) == {"text": "open the calculator", "kind": "desktop"}


def test_talking_needs_setting_up_first(tmp_path, monkeypatch):
    """Until its model is downloaded Prism says so, rather than failing on a recording."""
    from fastapi.testclient import TestClient
    from prism import voice
    from prism.server import app
    monkeypatch.setitem(config.OVERRIDES, "voice_model_dir", str(tmp_path / "none"))
    c = TestClient(app, base_url="http://127.0.0.1:8420")
    st = c.get("/api/voice").json()
    assert st["ready"] is False and st["size_mb"] > 100
    r = c.post("/api/voice/transcribe", content=_speech_wav(tmp_path / "s.wav").read_bytes(), headers={"content-type": "audio/wav"})
    assert r.status_code == 409 and "set up" in r.json()["detail"]
    assert c.post("/api/voice/transcribe", content=b"").status_code == 400
    # what the bars send is read without any extra packages: 16-bit WAV, any rate, to 16 kHz
    import wave
    p = tmp_path / "44k.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(b"\x00\x10" * 2 * 44100)
    x = voice._samples(p.read_bytes())
    assert abs(len(x) - 16000) < 5 and 0.12 < float(x.max()) < 0.13


def test_kwin_scripts_are_loaded_with_an_exact_signature():
    """KWin has loadScript(s) and loadScript(ss); left to guess, dbus-python can pick the one that refuses our arguments."""
    import re
    for name in ("screen_portal.py", "screen_overlay.py"):
        calls = re.findall(r"\.loadScript\(.*", (ROOT / "engines" / name).read_text(encoding="utf-8"))
        assert calls and all('signature="ss"' in c for c in calls), (name, calls)


def test_practice_browser_gets_a_second_chance(monkeypatch):
    from prism.computer import practice
    from prism.tools import testing
    monkeypatch.setattr(testing, "find_browser", lambda: "chrome")
    tries = []

    async def quits(self, browser):
        tries.append(browser)
        return None, "cannot open display"

    monkeypatch.setattr(practice.PracticeScreen, "_launch", quits)
    with pytest.raises(practice.ScreenError, match="didn't start. It said: cannot open display"):
        asyncio.run(practice.PracticeScreen().connect())
    assert len(tries) == 2
