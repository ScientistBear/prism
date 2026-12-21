"""Computer: an AI using the mouse and keyboard. The loop is tested against a fake screen and a scripted
model; the practice screen and (on Windows) the real desktop are driven for real."""
import asyncio
import io
import os
import py_compile
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

from prism import computer, config, ollama, procs
from prism.computer import pilot as pilot_mod
from prism.computer.pilot import Pilot, parse_text_actions, _point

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


def test_actions_written_as_text_are_understood():
    text = ('Opening Notes.\nclick(x=52, y=371, target="Notes (icon)")\ntype_text("hi, there (yes)", enter=True)\n'
            'press_keys("ctrl+s")\ndone(summary="Saved.")')
    calls = parse_text_actions(text)
    assert [c["function"]["name"] for c in calls] == ["click", "type_text", "press_keys", "done"]
    assert calls[0]["function"]["arguments"] == {"x": 52, "y": 371, "target": "Notes (icon)"}
    assert calls[1]["function"]["arguments"] == {"text": "hi, there (yes)", "enter": True}
    assert calls[2]["function"]["arguments"] == {"keys": "ctrl+s"}


@pytest.mark.parametrize("args,xy", [
    ({"x": 500, "y": 250}, (500, 250)), ({"x": "500", "y": "250.5"}, (500, 250.5)), ({"x": [500, 250]}, (500, 250)),
    ({"point": "(500, 250)"}, (500, 250)), ({"x": 1200, "y": -5}, (1000, 0)),
])
def test_coordinates_in_any_shape(args, xy):
    assert _point(args) == xy


# ---------------------------------------------------------------- the loop, against a fake screen

def _jpeg(w=320, h=180):
    out = io.BytesIO()
    Image.new("RGB", (w, h), (30, 60, 90)).save(out, "JPEG")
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
        return _jpeg()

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


def _reply(text="", calls=None, tools=True):
    ev = [{"message": {"content": text}}] if text else []
    if calls:
        ev.append({"message": {"tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in calls]}})
    ev.append({"done": True, "prompt_eval_count": 100, "eval_count": 10, "eval_duration": 10**8})
    return ev


@pytest.fixture
def world(monkeypatch):
    """A fake screen and a scripted model; answers to questions come from `answers`."""
    scr = FakeScreen()
    w = {"screen": scr, "replies": [], "sent": [], "answers": [], "tools": True, "on_ask": None}

    async def chat_stream(payload):
        w["sent"].append(payload)
        i = len(w["sent"]) - 1
        for ev in (w["replies"][i] if i < len(w["replies"]) else _reply(calls=[("done", {"summary": "ran out of script"})])):
            yield ev

    async def list_models():
        return [{"name": "vis"}]

    async def show(name):
        return {"tools": w["tools"], "vision": True, "thinking": False, "context_max": 32768}

    async def running():
        return [{"name": "vis"}]

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "list_models", list_models)
    monkeypatch.setattr(ollama, "show", show)
    monkeypatch.setattr(ollama, "running", running)
    monkeypatch.setattr(pilot_mod, "get", lambda kind: scr)
    monkeypatch.setattr(procs, "comfy_up", lambda: asyncio.sleep(0, False))
    monkeypatch.setitem(config.OVERRIDES, "computer_speed", "instant")
    monkeypatch.setitem(config.OVERRIDES, "computer_confirm", "risky")
    return w


def _go(w, task="do it", hook=None):
    async def run():
        p = Pilot()
        await p.start(task)
        seen = 0
        while p.busy():
            await asyncio.sleep(0.01)
            for ev in p.log.events[seen:]:
                seen += 1
                if ev["type"] == "ask":
                    p.answer(ev["id"], w["answers"].pop(0) if w["answers"] else None)
                if hook:
                    hook(p, ev)
        return p, p.log.events
    return asyncio.run(run())


def test_clicks_land_where_the_model_points(world):
    world["replies"] = [
        _reply("Opening Notes.", [("click", {"x": 250, "y": 500, "target": "Notes icon", "clicks": 2})]),
        _reply("Typing.", [("type_text", {"text": "milk", "enter": True}), ("press_keys", {"keys": "ctrl+s"})]),
        _reply("", [("done", {"summary": "Saved the note."})]),
    ]
    p, evs = _go(world)
    log = world["screen"].log
    assert ("move", 500, 500) in log  # 250/1000 of 2000 px, 500/1000 of 1000 px
    assert log.count(("button", "left", True)) == 2  # a double-click
    assert ("text", "milk") in log and ("key", "enter", True) in log
    assert ("key", "ctrl", True) in log and ("key", "s", True) in log
    end = [e for e in evs if e["type"] == "end"][0]
    assert end["outcome"] == "done" and end["summary"] == "Saved the note."
    # the model saw the screen each step, with the pointer and windows described
    last = world["sent"][1]["messages"][-1]
    assert last["images"] and "Notes — groceries" in last["content"]
    # and what it did before, as tool results
    assert any(m["role"] == "tool" and "Double-clicked" in m["content"] for m in world["sent"][1]["messages"])


def test_sending_waits_for_your_ok_and_no_means_no(world):
    world["replies"] = [
        _reply("Sending.", [("click", {"x": 900, "y": 900, "target": "Send button"})]),
        _reply("", [("done", {"summary": "Didn't send."})]),
    ]
    world["answers"] = [False]
    p, evs = _go(world)
    asks = [e for e in evs if e["type"] == "ask"]
    assert len(asks) == 1 and "Send button" in asks[0]["text"]
    assert ("button", "left", True) not in world["screen"].log
    assert any(m["role"] == "tool" and "said no" in m["content"] for m in world["sent"][1]["messages"])


def test_the_models_own_confirm_counts_as_your_ok(world):
    world["replies"] = [
        _reply("", [("confirm", {"action": "Delete old-report.txt for good"})]),
        _reply("", [("click", {"x": 100, "y": 100, "target": "Delete button"})]),
        _reply("", [("done", {"summary": "Deleted it."})]),
    ]
    world["answers"] = [True]
    p, evs = _go(world)
    assert len([e for e in evs if e["type"] == "ask"]) == 1  # asked once, not again for the click it was about
    assert ("button", "left", True) in world["screen"].log


def test_moving_the_mouse_pauses_it_and_resume_carries_on(world):
    world["replies"] = [
        _reply("", [("click", {"x": 100, "y": 100, "target": "File menu"})]),
        _reply("", [("click", {"x": 200, "y": 200, "target": "Open"})]),
        _reply("", [("done", {"summary": "ok"})]),
    ]
    state = {"paused": 0}

    def hook(p, ev):
        if ev["type"] == "action_done" and not state["paused"]:
            world["screen"].moved_at = time.time() + 0.01  # you grab the mouse right after the first click
        if ev["type"] == "status" and ev["state"] == "paused":
            state["paused"] += 1
            world["screen"].moved_at = None
            asyncio.get_running_loop().call_later(0.05, p.do_resume)
    p, evs = _go(world, hook=hook)
    assert state["paused"] == 1
    assert [e for e in evs if e["type"] == "end"][0]["outcome"] == "done"
    assert world["screen"].log.count(("button", "left", True)) == 2


def test_stop_ends_it(world):
    world["replies"] = [_reply("", [("wait", {"seconds": 5})])] * 5

    def hook(p, ev):
        if ev["type"] == "action" and ev["name"] == "wait":
            p.stop()
    t0 = time.time()
    p, evs = _go(world, hook=hook)
    assert [e for e in evs if e["type"] == "end"][0]["outcome"] == "stopped"
    assert time.time() - t0 < 8


def test_every_step_mode_asks_before_each_action(world, monkeypatch):
    monkeypatch.setitem(config.OVERRIDES, "computer_confirm", "every")
    world["replies"] = [_reply("", [("type_text", {"text": "hello"})]), _reply("", [("done", {"summary": "ok"})])]
    world["answers"] = [True]
    p, evs = _go(world)
    asks = [e for e in evs if e["type"] == "ask"]
    assert len(asks) == 1 and "hello" in asks[0]["text"]
    assert ("text", "hello") in world["screen"].log


def test_a_model_without_tools_writes_actions_as_text(world):
    world["tools"] = False
    world["replies"] = [_reply('I will open it.\nopen_app(name="Calculator")'), _reply('done(summary="Opened.")')]
    p, evs = _go(world)
    assert ("open", "Calculator") in world["screen"].log
    assert "tools" not in world["sent"][0]
    assert "write each action" in world["sent"][0]["messages"][0]["content"]
    assert not any(m["role"] == "tool" for m in world["sent"][1]["messages"])


def test_switching_windows_by_title(world):
    world["replies"] = [_reply("", [("switch_window", {"title": "groceries"})]), _reply("", [("done", {"summary": "ok"})])]
    _go(world)
    assert ("focus", "7") in world["screen"].log


def test_messages_while_it_works_reach_the_model(world):
    world["replies"] = [_reply("", [("wait", {"seconds": 0.5})]), _reply("", [("done", {"summary": "ok"})])]

    def hook(p, ev):
        if ev["type"] == "action" and ev["name"] == "wait":
            p.say("use the blue one")
    _go(world, hook=hook)
    assert any("use the blue one" in (m.get("content") or "") for m in world["sent"][1]["messages"])


def test_it_draws_on_the_screen_and_ticks_off_its_plan(world, monkeypatch):
    monkeypatch.setitem(config.OVERRIDES, "computer_confirm", "every")  # drawing never needs your OK, even then
    monkeypatch.setitem(config.OVERRIDES, "computer_instructions", "Always say hello first.")
    world["replies"] = [
        _reply("Showing you.", [("note", {"x": 500, "y": 100, "text": "This is Notes", "color": "yellow", "size": "l"}),
                                ("draw", {"shape": "arrow", "x": 400, "y": 200, "to_x": 260, "to_y": 480}),
                                ("draw", {"shape": "box", "x": 10, "y": 10}),  # a box needs its other corner: an error
                                ("checklist", {"x": 700, "y": 600, "title": "Plan", "items": ["Open Notes", "Write it"]})]),
        _reply("", [("check_item", {"id": "m3", "item": 2})]),
        _reply("", [("clear_marks", {"ids": ["m1"]})]),
        _reply("", [("done", {"summary": "Shown."})]),
    ]
    p, evs = _go(world)
    assert not [e for e in evs if e["type"] == "ask"]
    marks = [e["mark"] for e in evs if e["type"] == "mark"]
    assert [m["kind"] for m in marks] == ["note", "arrow", "checklist", "checklist"]
    assert marks[0] == {**marks[0], "id": "m1", "at": [500.0, 100.0], "text": "This is Notes", "color": "yellow", "size": "l"}
    assert marks[1]["to"] == [260.0, 480.0]
    assert [i["done"] for i in marks[3]["items"]] == [False, True]
    assert [e["ids"] for e in evs if e["type"] == "unmark"] == [["m1"]]
    assert list(p.marks["desktop"]) == ["m2", "m3"]  # what's still on the screen
    bad = [e for e in evs if e["type"] == "action_done" and not e["ok"]]
    assert len(bad) == 1 and "to_x" in bad[0]["result"]
    # it's told what it has drawn (so it can tick things off), and your standing instructions
    msgs = world["sent"][1]["messages"]
    assert "m3 checklist “Plan”" in msgs[-1]["content"] and "Always say hello first." in msgs[0]["content"]

    async def clear_all():
        n = p.clear_marks("desktop")
        await asyncio.sleep(0)
        return n
    assert asyncio.run(clear_all()) == 2 and not p.marks["desktop"]


def test_old_speed_names_still_work(world, monkeypatch):
    assert pilot_mod.SPEEDS["slow"] == pilot_mod.SPEEDS["deliberate"] and pilot_mod.SPEEDS["normal"] == pilot_mod.SPEEDS["balanced"]


def test_no_model_that_can_see(world, monkeypatch):
    async def show(name):
        return {"tools": True, "vision": False}
    monkeypatch.setattr(ollama, "show", show)
    p, evs = _go(world)
    end = [e for e in evs if e["type"] == "end"][0]
    assert end["outcome"] == "failed" and "see pictures" in end["summary"]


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
                        "/api/ping": {"ok": True}}.get(path, {}))

        def do_POST(self):
            self._json({"ok": True})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.stopping = False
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
