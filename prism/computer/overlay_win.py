"""Prism's Computer bar on Windows.

The orb and its status at the top of the screen, the panel you type into (Ctrl+Space), questions for you,
the glow on the AI's pointer and the notes, arrows and checklists the model draws: what web/overlay.html
shows on a Linux desktop, drawn with tkinter because Windows has no see-through web view to put it in.

Two always-on-top windows: one over the whole main display for the drawings, which every click goes
through, and a small one at the top for the orb, which takes clicks. Prism starts it when you share the
screen and stops it when you stop:

    python -m prism.computer.overlay_win --base http://127.0.0.1:8420

It follows Prism's event stream (/api/computer/events) like the web page does, with the standard library only.

Talking to it: Ctrl+Space (or the mic in the panel) records the microphone with Windows' own waveIn API,
notices when you stop talking and sends the recording to Prism (/api/voice/transcribe), which sends back
the words; they go in as a task, like typing them.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import urllib.error
import urllib.request
import wave

from .ears import Ears

WIN = sys.platform == "win32"
KEY = "#010203"  # the colour that is see-through
COLORS = {"red": "#ff4d4f", "white": "#ffffff", "yellow": "#ffd43b", "green": "#40d37a", "blue": "#4aa3ff", "orange": "#ff9f2e",
          "purple": "#b18cff", "pink": "#ff74c8", "black": "#111111", "gray": "#b9c0cc", "grey": "#b9c0cc"}
GLIDE = {"deliberate": 1.0, "slow": 1.0, "balanced": 0.5, "normal": 0.5, "fast": 0.2, "instant": 0.0}
CURSOR = [(2, 1.5), (2, 16.5), (6.2, 12.6), (9, 18.6), (11.6, 17.4), (8.9, 11.6), (14.6, 11.4)]
MODS = {"alt": 1, "ctrl": 2, "control": 2, "shift": 4, "win": 8, "super": 8, "meta": 8}
VKS = {"space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, **{f"f{i}": 0x6F + i for i in range(1, 13)}}

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x20, 0x80, 0x80000, 0x08000000


def log(*a):
    print(time.strftime("%H:%M:%S"), "bar:", *a, flush=True)


LISTENED = r"(please )?(stop listening|mic off|turn off the mic(rophone)?)"  # said, it's for the bar itself


def color(name, default):
    n = str(name or "").lower()
    if n in COLORS:
        return COLORS[n]
    return n if n.startswith("#") and len(n) in (4, 7) else default


def hotkey(combo: str) -> tuple[int, int] | None:
    parts = [p.strip().lower() for p in combo.replace("-", "+").split("+") if p.strip()]
    if not parts:
        return None
    mods = sum(MODS.get(p, 0) for p in parts[:-1])
    k = parts[-1]
    vk = VKS.get(k) or (ord(k.upper()) if len(k) == 1 and k.isalnum() else 0)
    return (mods, vk) if vk else None


class Mic:
    """The microphone, through winmm's waveIn (or a WAV file, for tests), in a thread until Ears says stop."""

    def __init__(self, on_level, on_done, file: str = "", on_phrase=None):
        self.on_level, self.on_done, self.file = on_level, on_done, file
        self.on_phrase = on_phrase  # it keeps listening: each thing you say goes here
        self.stopping, self.cancelled = False, False
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self, cancel=False):
        self.cancelled = self.cancelled or cancel
        self.stopping = True

    def _over(self, ears: Ears, done: bool) -> bool:
        """You stopped talking: that's the end of it, or on to the next thing you say."""
        if done and self.on_phrase and ears.total < 1800:
            self.on_phrase(ears.wav())
            ears.next()
            return False
        return done

    def _run(self):
        ears = Ears(keep=bool(self.on_phrase))
        try:
            if self.file:
                with wave.open(self.file) as w:
                    if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
                        raise RuntimeError("the test recording must be 16 kHz mono 16-bit")
                    while not self.stopping:
                        chunk = w.readframes(1600) or b"\0" * 3200  # then quiet
                        level, done = ears.feed(chunk)
                        self.on_level(level)
                        if self._over(ears, done):
                            break
                        time.sleep(0.01)
            else:
                self._wavein(ears)
        except Exception as e:  # noqa: BLE001
            log("microphone:", e)
            self.on_done(None, str(e), False)
            return
        self.on_done(None if self.cancelled or not ears.spoke else ears.wav(), "", self.cancelled)

    def _wavein(self, ears: Ears):
        w = ctypes.windll.winmm
        if not w.waveInGetNumDevs():
            raise RuntimeError("No microphone found")

        class FMT(ctypes.Structure):
            _fields_ = [("tag", ctypes.c_ushort), ("ch", ctypes.c_ushort), ("rate", ctypes.c_ulong), ("bps", ctypes.c_ulong),
                        ("align", ctypes.c_ushort), ("bits", ctypes.c_ushort), ("cb", ctypes.c_ushort)]

        class HDR(ctypes.Structure):
            _fields_ = [("data", ctypes.c_void_p), ("length", ctypes.c_ulong), ("recorded", ctypes.c_ulong), ("user", ctypes.c_size_t),
                        ("flags", ctypes.c_ulong), ("loops", ctypes.c_ulong), ("next", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]

        w.waveInOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint, ctypes.POINTER(FMT), ctypes.c_size_t,
                                 ctypes.c_size_t, ctypes.c_ulong]
        for f in ("waveInPrepareHeader", "waveInUnprepareHeader", "waveInAddBuffer"):
            getattr(w, f).argtypes = [ctypes.c_void_p, ctypes.POINTER(HDR), ctypes.c_uint]
        for f in ("waveInStart", "waveInStop", "waveInReset", "waveInClose"):
            getattr(w, f).argtypes = [ctypes.c_void_p]
        fmt = FMT(1, 1, 16000, 32000, 2, 16, 0)
        h = ctypes.c_void_p()
        r = w.waveInOpen(ctypes.byref(h), 0xFFFFFFFF, ctypes.byref(fmt), 0, 0, 0)  # WAVE_MAPPER, CALLBACK_NULL
        if r:
            raise RuntimeError(f"The microphone didn't open (error {r}). Is it allowed in Windows' privacy settings?")
        size = 3200  # 100 ms
        bufs = [ctypes.create_string_buffer(size) for _ in range(4)]
        hdrs = [HDR(ctypes.cast(b, ctypes.c_void_p), size, 0, 0, 0, 0, None, 0) for b in bufs]
        hs = ctypes.sizeof(HDR)
        try:
            for hd in hdrs:
                w.waveInPrepareHeader(h, ctypes.byref(hd), hs)
                w.waveInAddBuffer(h, ctypes.byref(hd), hs)
            w.waveInStart(h)
            i = 0
            while not self.stopping:
                hd = hdrs[i]
                if not hd.flags & 1:  # WHDR_DONE
                    time.sleep(0.015)
                    continue
                level, done = ears.feed(ctypes.string_at(hd.data, hd.recorded))
                self.on_level(level)
                if self._over(ears, done):
                    break
                w.waveInUnprepareHeader(h, ctypes.byref(hd), hs)
                hd.flags, hd.recorded = 0, 0
                w.waveInPrepareHeader(h, ctypes.byref(hd), hs)
                w.waveInAddBuffer(h, ctypes.byref(hd), hs)
                i = (i + 1) % len(hdrs)
        finally:
            w.waveInStop(h)
            w.waveInReset(h)
            for hd in hdrs:
                w.waveInUnprepareHeader(h, ctypes.byref(hd), hs)
            w.waveInClose(h)


class Prism:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def get(self, path: str, timeout: float = 5):
        with urllib.request.urlopen(self.base + path, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")

    def send(self, path: str, body: dict | None = None, method: str = "POST"):
        def go():
            try:
                req = urllib.request.Request(self.base + path, data=json.dumps(body or {}).encode(), method=method,
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=10).read()
            except Exception as e:  # noqa: BLE001
                log(path, e)
        threading.Thread(target=go, daemon=True).start()


class Bar:
    def __init__(self, base: str, kind: str, shortcut: str, selftest: str = "", mic_file: str = "", listen_now: bool = False):
        self.api = Prism(base)
        self.kind = kind
        self.q: queue.Queue = queue.Queue()
        self.selftest = selftest
        if WIN:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)  # the same pixels as Prism's screenshots
            except (AttributeError, OSError):
                ctypes.windll.user32.SetProcessDPIAware()
        self.root = tk.Tk()
        self.root.withdraw()
        if WIN:
            u = ctypes.windll.user32
            self.W, self.H = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
            try:
                dpi = u.GetDpiForSystem()
            except AttributeError:
                dpi = 96
        else:
            self.W, self.H = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            dpi = 96
        self.k = max(1.0, dpi / 96)
        self.family = "Segoe UI" if WIN else "DejaVu Sans"
        self.fonts: dict = {}
        self.f_pill, self.f_small, self.f_body = self.font(12.5), self.font(12, False), self.font(14, False)

        self.state, self.task, self.mine, self.say, self.saying = "idle", "", False, "", False
        self.flash, self.flash_until, self.speed = None, 0.0, "balanced"
        self.open, self.paused_for_typing = False, False
        self.asks: dict[str, dict] = {}
        self.marks: dict[str, dict] = {}
        self.halo_at, self.halo_until = None, 0.0
        self.angle = 0.0
        self.misses = 0
        self.aside_until = 0.0
        self.focused_ask = ""
        self.voice, self.listen_key, self.mic_file = False, True, mic_file
        self.mic: Mic | None = None
        self.listening, self.hearing, self.level = False, False, 0.0
        self.keep, self.talked_at = True, 0.0  # it keeps listening until you say so (or nothing happens for a while)
        self.heard: list[str] = []  # what it heard (the self-test reports it)

        # the drawings: the whole main display, see-through, every click goes through it
        self.ink = tk.Toplevel(self.root)
        self.ink.title("Prism Computer bar (drawings)")
        self.ink.overrideredirect(True)
        self.ink.geometry(f"{self.W}x{self.H}+0+0")
        self.ink.configure(bg=KEY)
        self.ink.attributes("-topmost", True)
        if WIN:
            self.ink.attributes("-transparentcolor", KEY)
        self.cv = tk.Canvas(self.ink, width=self.W, height=self.H, bg=KEY, highlightthickness=0)
        self.cv.pack()

        # the orb, its pill, the panel and questions: takes clicks
        self.bar = tk.Toplevel(self.root)
        self.bar.title("Prism Computer bar")
        self.bar.overrideredirect(True)
        self.bar.configure(bg=KEY)
        self.bar.attributes("-topmost", True)
        if WIN:
            self.bar.attributes("-transparentcolor", KEY)
        self.bc = tk.Canvas(self.bar, bg=KEY, highlightthickness=0)
        self.bc.pack(fill="both", expand=True)
        self.entry_var = tk.StringVar()
        self.entry = tk.Entry(self.bar, textvariable=self.entry_var, relief="flat", bd=0, font=self.font(14, False), bg="#262a33",
                              fg="#eef2f8", insertbackground="#eef2f8")
        self.entry.bind("<Return>", lambda e: self.send())
        self.entry.bind("<Escape>", lambda e: (self.stop_listening(True), self.close_panel(False)))
        self.entry.bind("<Key>", lambda e: self.stop_listening(True) if self.listening and e.char else None)  # typing instead
        self.answer_var = tk.StringVar()
        self.answer_entry = tk.Entry(self.bar, textvariable=self.answer_var, relief="flat", bd=0, font=self.font(13.5, False),
                                     bg="#262a33", fg="#eef2f8", insertbackground="#eef2f8")
        self.root.update_idletasks()
        self.ink.update()
        self.bar.update()
        self._styles()

        self.boot()
        threading.Thread(target=self.follow, daemon=True).start()
        threading.Thread(target=self.watch, daemon=True).start()
        hk = hotkey(shortcut) if WIN and shortcut else None
        if hk:
            threading.Thread(target=self.hotkey_loop, args=hk, daemon=True).start()
        self.render()
        self.root.after(40, self.pump)
        self.root.after(50, self.tick)
        if listen_now:
            self.root.after(800, lambda: self.q.put(("toggle", None)))
        if selftest:
            self.root.after(5000 if listen_now else 3500, self.report)

    def font(self, px: float, bold: bool = True) -> tkfont.Font:
        key = (px, bold)
        if key not in self.fonts:
            self.fonts[key] = tkfont.Font(root=self.root, family=self.family, size=-round(px * self.k), weight="bold" if bold else "normal")
        return self.fonts[key]

    # ---------------------------------------------------------------- windows

    def _hwnd(self, w) -> int:
        try:
            return int(w.wm_frame(), 16)
        except (ValueError, tk.TclError):
            return w.winfo_id()

    def _ex(self, w, add=0, remove=0):
        if not WIN:
            return
        u = ctypes.windll.user32
        h = self._hwnd(w)
        st = u.GetWindowLongW(h, GWL_EXSTYLE)
        u.SetWindowLongW(h, GWL_EXSTYLE, (st | add) & ~remove)

    def _styles(self):
        self._ex(self.ink, WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
        self._ex(self.bar, WS_EX_TOOLWINDOW | (0 if self.open else WS_EX_NOACTIVATE), 0 if not self.open else WS_EX_NOACTIVATE)
        self.bar.lift()

    # ---------------------------------------------------------------- Prism

    def boot(self):
        try:
            st = self.api.get(f"/api/computer?kind={self.kind}")
            marks = self.api.get(f"/api/computer/marks?kind={self.kind}")
            settings = self.api.get("/api/settings")
            self.speed = settings.get("computer_speed") or "balanced"
            self.listen_key = settings.get("computer_listen") is not False
            self.keep = settings.get("computer_talk") != "once"
            self.voice = bool(self.api.get("/api/voice").get("ready"))
            p = st.get("pilot") or {}
            self.state, self.task = p.get("state", "idle"), p.get("task") or ""
            self.mine = (p.get("kind") or "desktop") == self.kind
            self.run, self.replay_to = p.get("run", ""), int(p.get("events") or 0)
            for m in marks.get("marks") or []:
                self.marks[m["id"]] = m
        except Exception as e:  # noqa: BLE001
            log("boot:", e)
            self.run, self.replay_to = "", 0
        self.draw_marks()

    def follow(self):
        run, nxt, retry = self.run, 0, 0
        while True:
            try:
                with urllib.request.urlopen(f"{self.api.base}/api/computer/events?run={run}&start={nxt}", timeout=60) as r:
                    retry = 0
                    for raw in r:
                        line = raw.decode("utf-8", "replace").strip()
                        if not line.startswith("data:"):
                            continue
                        ev = json.loads(line[5:])
                        if ev.get("type") == "ping":
                            continue
                        if ev.get("run") and ev["run"] != run:
                            run, nxt, self.replay_to = ev["run"], 0, 0
                        nxt = int(ev.get("seq", nxt)) + 1
                        self.q.put(("ev", ev))
            except Exception:  # noqa: BLE001
                retry += 1
                time.sleep(min(8, 0.5 * 2 ** retry))

    def watch(self):
        while True:
            time.sleep(10)
            try:
                self.api.get("/api/ping", timeout=3)
                self.misses = 0
            except Exception:  # noqa: BLE001
                self.misses += 1
                if self.misses >= 4:
                    self.q.put(("quit", None))
                    return

    def hotkey_loop(self, mods: int, vk: int):
        from ctypes import wintypes
        u = ctypes.windll.user32
        if not u.RegisterHotKey(None, 1, mods | 0x4000, vk):  # MOD_NOREPEAT
            log("the shortcut is taken by another app")
            return
        msg = wintypes.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312:  # WM_HOTKEY
                self.q.put(("toggle", None))

    def pump(self):
        caught_up = False
        try:
            while True:
                what, ev = self.q.get_nowait()
                if what == "ev":
                    if ev.get("seq") is not None and ev["seq"] < self.replay_to:
                        self.replay(ev)
                        caught_up = True
                    else:
                        self.on_event(ev)
                elif what == "toggle":
                    self.toggle()
                elif what == "level":
                    self.level = ev
                    if self.listening:
                        self.draw_level()
                elif what == "recorded":
                    self.on_recorded(*ev)
                elif what == "phrase":
                    self.transcribe(ev, True)
                elif what == "heard":
                    self.on_heard(*ev)
                elif what == "voice":
                    self.voice = ev
                    self.render()
                elif what == "quit":
                    self.root.destroy()
                    return
        except queue.Empty:
            pass
        if caught_up:
            self.render()
        self.root.after(40, self.pump)

    # ---------------------------------------------------------------- events (as web/overlay.html)

    def replay(self, ev):
        t = ev.get("type")
        if t == "ask":
            self.asks[ev["id"]] = ev
        elif t == "answered":
            self.asks.pop(ev.get("id"), None)
        elif t in ("text", "step", "task"):
            self.on_event(ev, quiet=True)

    def on_event(self, ev, quiet=False):
        t = ev.get("type")
        mine_kind = (ev.get("kind") or "desktop") == self.kind
        if t == "status":
            self.state, self.task = ev.get("state", "idle"), ev.get("task") or self.task
            self.mine = (ev.get("kind") or "desktop") == self.kind
            if self.state != "paused":
                self.paused_for_typing = False
            if self.state == "idle":
                self.say = ""
                self.asks.clear()
        elif t == "task" and mine_kind:
            self.task, self.say = ev.get("text", ""), ""
        elif t == "step" and ev.get("phase") == "thinking":
            self.saying = True
        elif t == "text":
            if self.saying:
                self.say, self.saying = "", False
            self.say = " ".join((self.say + ev.get("text", "")).split())[:140]
        elif t == "action" and self.mine and ev.get("at") and ev.get("name") in ("click", "move", "scroll", "drag", "point"):
            self.step_aside(ev["at"])
            g = self.move_halo(ev["at"])
            if ev["name"] == "click":
                self.root.after(int(g * 1000), lambda at=ev["at"]: self.ripple(at))
            if ev["name"] == "drag" and ev.get("to"):
                self.root.after(int(g * 1000), lambda to=ev["to"]: self.move_halo(to, max(g, 0.3)))
        elif t == "ask" and self.mine:
            self.asks[ev["id"]] = ev
        elif t == "answered":
            self.asks.pop(ev.get("id"), None)
        elif t == "mark" and mine_kind and ev.get("mark"):
            self.marks[ev["mark"]["id"]] = ev["mark"]
            self.draw_marks()
        elif t == "unmark" and mine_kind:
            for i in (ev.get("ids") or list(self.marks)):
                self.marks.pop(i, None)
            self.draw_marks()
        elif t == "end" and self.mine and not quiet:
            self.asks.clear()
            o, summ = ev.get("outcome"), ev.get("summary") or ""
            text = {"done": "Done" + (" · " + summ if summ else ""), "stopped": "Stopped", "limit": "Stopped at the step limit"}.get(
                o, "Couldn’t finish" + (" · " + summ if summ else ""))
            self.flash_text(text, "" if o in ("done", "stopped") else "bad", 5 if o == "done" else 6)
        elif t == "error" and self.mine and not quiet:
            self.flash_text(ev.get("text", ""), "bad", 6)
        elif t == "notice" and self.mine and not quiet:
            self.flash_text(ev.get("text", ""), "warn", 4)
        if not quiet:
            self.render()

    def flash_text(self, text, cls, seconds):
        self.flash, self.flash_until = (text, cls), time.time() + seconds
        self.root.after(int(seconds * 1000) + 30, self.render)

    # ---------------------------------------------------------------- the panel

    def toggle(self):
        """Ctrl+Space: with speech recognition set up it listens at once; press again when you're done."""
        if self.listening:
            return self.stop_listening()
        if self.open:
            return self.close_panel(False)
        if self.voice and self.listen_key and self.keep:  # the keyboard stays with what you're doing
            return self.start_listening()
        self.open_panel()
        if self.voice and self.listen_key:
            self.start_listening()

    def check_voice(self):
        def go():
            try:
                self.q.put(("voice", bool(self.api.get("/api/voice").get("ready"))))
                self.keep = self.api.get("/api/settings").get("computer_talk") != "once"
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=go, daemon=True).start()

    def start_listening(self):
        if self.listening or self.hearing or not self.voice:
            return
        self.listening, self.level = True, 0.0
        if not self.keep and self.mine and self.state in ("running", "starting"):
            self.paused_for_typing = True
            self.api.send("/api/computer/pause", {"reason": "Paused while you talk."})
        self.api.send("/api/voice/quiet")
        self.mic = Mic(lambda v: self.q.put(("level", v)), lambda wav, err, cancelled: self.q.put(("recorded", (wav, err, cancelled))),
                       self.mic_file, (lambda wav: self.q.put(("phrase", wav))) if self.keep else None)
        self.talked_at = time.time()
        self.attend()
        self.render()

    def attend(self):
        """While it listens the model keeps up with the screen, so it starts as soon as you've said it."""
        if not self.listening:
            return
        if self.keep and self.state == "idle" and time.time() - self.talked_at > 90:
            return self.stop_listening(True)
        if self.state != "idle":
            self.talked_at = time.time()
        self.api.send("/api/computer/attend", {"kind": self.kind})
        self.root.after(20000, self.attend)

    def stop_listening(self, cancel=False):
        if self.mic:
            self.mic.stop(cancel)
        if cancel:  # the end of the recording comes back as "recorded", cancelled
            self.listening = False
            self.render()

    def on_recorded(self, wav, err, cancelled):
        """The recording is in (or not): Prism turns it into words."""
        self.mic, self.listening = None, False
        if not wav:
            if self.paused_for_typing and not self.open:
                self.api.send("/api/computer/resume")
                self.paused_for_typing = False
            if not cancelled:
                self.flash_text(err or "Didn’t catch that", "bad" if err else "warn", 2.5)
            self.render()
            return
        self.transcribe(wav)

    def transcribe(self, wav, more=False):
        self.hearing = True
        self.talked_at = time.time()
        self.render()

        def go():
            text, e2 = "", ""
            try:
                req = urllib.request.Request(self.api.base + "/api/voice/transcribe", data=bytes(wav), method="POST",
                                             headers={"Content-Type": "audio/wav"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    text = json.loads(r.read()).get("text", "")
            except urllib.error.HTTPError as ex:
                try:
                    e2 = json.loads(ex.read()).get("detail") or str(ex)
                except ValueError:
                    e2 = str(ex)
            except Exception as ex:  # noqa: BLE001
                e2 = f"Prism didn't answer ({ex.__class__.__name__})"
            self.q.put(("heard", (text, e2, more)))
        threading.Thread(target=go, daemon=True).start()

    def on_heard(self, text, err, more=False):
        """What you said goes in as a task, like typing it."""
        self.hearing = False
        text = (text or "").strip()
        if text and re.fullmatch(LISTENED, text.lower().strip(" .!")):
            self.stop_listening(True)
        elif text:
            self.heard.append(text)
            if not more:
                self.close_panel(True)
            self.say = ""
            if not (self.mine and self.state != "idle"):
                self.task = text
            self.flash_text("You: " + text, "", 2.5)
            self.api.send("/api/computer/task", {"text": text, "kind": self.kind})
        elif err or not more:
            if self.paused_for_typing and not self.open:
                self.api.send("/api/computer/resume")
                self.paused_for_typing = False
            self.flash_text(err or "Didn’t catch that", "bad" if err else "warn", 2.5)
        self.render()

    def open_panel(self):
        self.open = True
        self.api.send("/api/computer/attend", {"kind": self.kind})  # the model loads and looks while you type
        self.check_voice()
        self._styles()
        self.render()
        self.bar.focus_force()
        self.entry.focus_set()
        if self.mine and self.state in ("running", "starting"):
            self.paused_for_typing = True
            self.api.send("/api/computer/pause", {"reason": "Paused while you type a message."})

    def close_panel(self, sent: bool):
        self.open = False
        self._styles()
        self.render()
        if self.paused_for_typing and not sent:
            self.api.send("/api/computer/resume")
        self.paused_for_typing = False

    def send(self):
        text = self.entry_var.get().strip()
        if not text:
            return
        self.entry_var.set("")
        self.close_panel(True)
        self.say, self.task = "", text
        self.api.send("/api/computer/task", {"text": text, "kind": self.kind})

    def answer(self, aid, value):
        self.asks.pop(aid, None)
        self.answer_var.set("")
        self.render()
        self.api.send("/api/computer/answer", {"id": aid, "value": value})

    def set_speed(self, v):
        self.speed = v
        self.render()
        self.api.send("/api/settings", {"computer_speed": v}, "PUT")

    # ---------------------------------------------------------------- drawing helpers

    def rrect(self, c, x1, y1, x2, y2, r, **kw):
        r = min(r, (x2 - x1) / 2, (y2 - y1) / 2)
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return c.create_polygon(pts, smooth=True, **kw)

    def px(self, at):
        return at[0] / 1000 * self.W, at[1] / 1000 * self.H

    # ---------------------------------------------------------------- the bar

    def pill(self):
        if self.hearing:
            return "Got it…", "listen", None
        if self.flash and time.time() < self.flash_until:
            return self.flash[0], self.flash[1], None
        if self.listening and not (self.keep and self.mine and self.state in ("running", "starting", "asking")):
            return "Listening…", "listen", "listen"
        if self.mine:
            if self.state == "asking":
                return "Waiting for you", "warn", "stop"
            if self.state == "paused":
                return ("Paused while you type" if self.paused_for_typing else "Paused · you have the mouse"), "", "play"
            if self.state == "starting":
                return "Starting…", "", "stop"
            if self.state == "running":
                return (self.say or self.task or "Working…") + (" · mic on" if self.listening else ""), "", "stop"
        return "Ready" + (" · Ctrl+Space" if not self.open else ""), "", None

    def render(self):
        c, k = self.bc, self.k
        c.delete("all")
        for w in (self.entry, self.answer_entry):
            w.place_forget()
        text, cls, btn = self.pill()
        text = text if len(text) < 64 else text[:62] + "…"
        tw = self.f_pill.measure(text)
        lvl = 22 * k if btn == "listen" else 0
        pw = tw + lvl + (12 + 8 + (19 + 4 if btn else 4)) * k
        width = max(pw, 440 * k if self.open else 0, 380 * k if self.asks else 0, 60 * k) + 24 * k
        cx = width / 2
        y = 8 * k
        self.orb_c = (cx, y + 22 * k)
        self.draw_orb()
        c.tag_bind("orb", "<Button-1>", lambda e: self.close_panel(False) if self.open else self.open_panel())
        y += 48 * k
        # the pill
        bg = {"warn": "#fff4df", "bad": "#ffe4e1", "listen": "#e9f3ff"}.get(cls, "#f2f5fa")
        x1 = cx - pw / 2
        self.rrect(c, x1, y, x1 + pw, y + 26 * k, 13 * k, fill=bg, outline="", tags="pill")
        self.lvl_at = (x1 + 12 * k, y + 13 * k)
        c.create_text(x1 + 12 * k + lvl, y + 13 * k, text=text, anchor="w", font=self.f_pill, fill="#151b26", tags="pill")
        if lvl:
            self.draw_level()
        c.tag_bind("pill", "<Button-1>", lambda e: None if self.open else self.open_panel())
        if btn:
            bx, by = x1 + pw - 13.5 * k, y + 13 * k
            c.create_oval(bx - 9.5 * k, by - 9.5 * k, bx + 9.5 * k, by + 9.5 * k, fill="#10141b", outline="", tags="btn")
            if btn in ("stop", "listen"):
                c.create_rectangle(bx - 3.5 * k, by - 3.5 * k, bx + 3.5 * k, by + 3.5 * k, fill="#ffffff", outline="", tags="btn")
            else:
                c.create_polygon(bx - 2.5 * k, by - 4.5 * k, bx - 2.5 * k, by + 4.5 * k, bx + 4.5 * k, by, fill="#ffffff", outline="", tags="btn")
            c.tag_bind("btn", "<Button-1>", lambda e: self.stop_listening() if btn == "listen" else
                       self.api.send("/api/computer/resume" if btn == "play" else "/api/computer/stop"))
        y += 32 * k
        if self.open:
            y = self.draw_panel(cx, y)
        for a in list(self.asks.values())[:2]:
            y = self.draw_card(cx, y, a)
        self.bar_rect = (int(self.W / 2 - width / 2), 0, int(width), int(y + 4 * k))
        self.bar.geometry(f"{int(width)}x{int(y + 4 * k)}+{self.bar_rect[0]}+0")
        c.configure(width=int(width), height=int(y + 4 * k))

    def draw_level(self):
        c, k = self.bc, self.k
        c.delete("lvl")
        x, y = self.lvl_at
        for i in range(4):
            h = 4 * k + min(10 * k, self.level * 40 * k * (1 + ((i * 7) % 3) / 3))
            c.create_rectangle(x + i * 5 * k, y - h / 2, x + i * 5 * k + 3 * k, y + h / 2, fill="#2f8cff", outline="", tags="lvl")

    def draw_orb(self):
        c, k = self.bc, self.k
        c.delete("orb")
        cx, cy = self.orb_c
        busy = self.mine and self.state in ("running", "starting")
        tint = {"asking": ("#ffb340", "#ffc766", "#ffd88f"), "paused": ("#8b939e", "#a3aab4", "#c2c8cf")}.get(
            self.state if self.mine else "", ("#2f83ee", "#4a9ff5", "#7cc0ff"))
        pulse = 1 + (0.06 * math.sin(time.time() * 4) if busy else 0)
        for i in range(5):
            a = math.radians(self.angle + i * 72)
            px, py = cx + math.sin(a) * 6 * k * pulse, cy - math.cos(a) * 6 * k * pulse
            r = 14 * k * pulse
            c.create_oval(px - r, py - r, px + r, py + r, fill=tint[i % 2], outline="", tags="orb")
        r = 13 * k * pulse
        c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=tint[2], outline="", tags="orb")
        s = 1.05 * k
        pts = [(cx - 7 * s + x * s, cy - 10 * s + y * s) for x, y in CURSOR]
        c.create_polygon([v for p in pts for v in p], fill="#0d2a58", outline="#e9f6ff", width=1, tags="orb")

    def draw_panel(self, cx, y):
        c, k = self.bc, self.k
        w = 440 * k
        x1 = cx - w / 2
        h = 104 * k
        self.rrect(c, x1, y, x1 + w, y + h, 18 * k, fill="#14171e", outline="")
        self.rrect(c, x1 + 10 * k, y + 10 * k, x1 + w - 10 * k, y + 52 * k, 13 * k, fill="#262a33", outline="")
        self.entry.place(x=x1 + 22 * k, y=y + 17 * k, width=w - 126 * k, height=28 * k)
        sx, sy = x1 + w - 32 * k, y + 31 * k
        mx = sx - 36 * k
        on = self.listening
        c.create_oval(mx - 16 * k, sy - 16 * k, mx + 16 * k, sy + 16 * k, fill="#e5484d" if on else "#323743", outline="", tags="mic")
        ink = "#ffffff" if (self.voice or on) else "#6c7380"
        self.rrect(c, mx - 4 * k, sy - 9 * k, mx + 4 * k, sy + 3 * k, 4 * k, fill=ink, outline="", tags="mic")
        c.create_arc(mx - 7 * k, sy - 6 * k, mx + 7 * k, sy + 7 * k, start=180, extent=180, style="arc", outline=ink, width=1.8 * k, tags="mic")
        c.create_line(mx, sy + 7 * k, mx, sy + 10 * k, fill=ink, width=1.8 * k, tags="mic")
        c.tag_bind("mic", "<Button-1>", lambda e: self.stop_listening() if self.listening else (
            self.start_listening() if self.voice else self.flash_text("Set up speech recognition in Prism’s Computer page first", "warn", 4)))
        c.create_oval(sx - 16 * k, sy - 16 * k, sx + 16 * k, sy + 16 * k, fill="#2f8cff", outline="", tags="send")
        c.create_line(sx, sy + 7 * k, sx, sy - 7 * k, fill="#ffffff", width=2.4 * k, tags="send")
        c.create_line(sx - 6 * k, sy - 1 * k, sx, sy - 7 * k, sx + 6 * k, sy - 1 * k, fill="#ffffff", width=2.4 * k, tags="send")
        c.tag_bind("send", "<Button-1>", lambda e: self.send())
        ry = y + 76 * k
        c.create_text(x1 + 14 * k, ry, text="Speed", anchor="w", font=self.f_small, fill="#a8b0bd")
        bx = x1 + 60 * k
        cur = {"slow": "deliberate", "normal": "balanced", "instant": "fast"}.get(self.speed, self.speed)
        for v, label in (("deliberate", "Deliberate"), ("balanced", "Balanced"), ("fast", "Fast")):
            tw = self.f_small.measure(label) + 18 * k
            tag = f"sp_{v}"
            self.rrect(c, bx, ry - 12 * k, bx + tw, ry + 12 * k, 7 * k, fill="#3a404c" if v == cur else "#22262e", outline="", tags=tag)
            c.create_text(bx + tw / 2, ry, text=label, font=self.f_small, fill="#ffffff" if v == cur else "#b8c0cc", tags=tag)
            c.tag_bind(tag, "<Button-1>", lambda e, v=v: self.set_speed(v))
            bx += tw + 3 * k
        ex = x1 + w - 14 * k
        for tag, label, fn in (("prism", "Prism", lambda e: (self.close_panel(False), os.startfile(self.api.base + "/#/computer") if WIN else None)),
                               ("clear", "Clear marks", lambda e: self.api.send("/api/computer/marks/clear", {"kind": self.kind}))):
            c.create_text(ex, ry, text=label, anchor="e", font=self.f_small, fill="#c6ccd6", tags=tag)
            c.tag_bind(tag, "<Button-1>", fn)
            ex -= self.f_small.measure(label) + 16 * k
        return y + h + 6 * k

    def draw_card(self, cx, y, a):
        c, k = self.bc, self.k
        w = 380 * k
        x1 = cx - w / 2
        confirm = a.get("kind") == "confirm"
        q = a.get("text") or ""
        qid = c.create_text(x1 + 14 * k, y + 32 * k, text=q, anchor="nw", width=w - 28 * k, font=self.font(14), fill="#eef2f8")
        qh = c.bbox(qid)[3] - c.bbox(qid)[1]
        h = (32 + 12 + (40 if confirm else 78)) * k + qh
        bg = self.rrect(c, x1, y, x1 + w, y + h, 16 * k, fill="#14171e", outline="#a0722a", width=1)
        c.tag_lower(bg)
        c.create_text(x1 + 14 * k, y + 16 * k, text="OKAY TO DO THIS?" if confirm else "PRISM ASKS", anchor="w", font=self.font(11), fill="#ffb340")
        by = y + 32 * k + qh + 12 * k
        if not confirm:
            self.rrect(c, x1 + 12 * k, by, x1 + w - 12 * k, by + 32 * k, 10 * k, fill="#262a33", outline="")
            self.answer_entry.place(x=x1 + 22 * k, y=by + 4 * k, width=w - 44 * k, height=24 * k)
            self.answer_entry.bind("<Return>", lambda e, aid=a["id"]: self.answer(aid, self.answer_var.get()))
            by += 40 * k
        bx = x1 + w - 12 * k
        buttons = (("Allow", True, True), ("Don’t", False, False)) if confirm else (("Send", None, True), ("Skip", "", False))
        for i, (label, value, primary) in enumerate(buttons):
            tw = self.font(13).measure(label) + 28 * k
            tag = f"card_{a['id']}_{i}"
            self.rrect(c, bx - tw, by, bx, by + 30 * k, 10 * k, fill="#2f8cff" if primary else "#2b3039", outline="", tags=tag)
            c.create_text(bx - tw / 2, by + 15 * k, text=label, font=self.font(13), fill="#ffffff", tags=tag)
            if value is None:
                c.tag_bind(tag, "<Button-1>", lambda e, aid=a["id"]: self.answer(aid, self.answer_var.get()))
            else:
                c.tag_bind(tag, "<Button-1>", lambda e, aid=a["id"], v=value: self.answer(aid, v))
            bx -= tw + 8 * k
        if not confirm and not self.open and self.focused_ask != a["id"]:  # once per question: you're asked to type
            self.focused_ask = a["id"]
            self._ex(self.bar, 0, WS_EX_NOACTIVATE)
            self.bar.focus_force()
            self.answer_entry.focus_set()
        return y + h + 6 * k

    def tick(self):
        busy = self.mine and self.state in ("running", "starting")
        self.angle = (self.angle + (360 / 3.2 if busy else 360 / 22) * 0.05) % 360
        self.draw_orb()
        if self.flash and time.time() > self.flash_until:
            self.flash = None
            self.render()
        if self.aside_until and time.time() > self.aside_until:
            self.aside_until = 0
            self.bar.deiconify()
            self._styles()
        self.root.after(50, self.tick)

    def step_aside(self, at):
        """When the AI is about to click where the bar is, get out of the way of that click."""
        x, y = self.px(at)
        bx, by, bw, bh = getattr(self, "bar_rect", (0, 0, 0, 0))
        if bx - 4 <= x <= bx + bw + 4 and by - 4 <= y <= by + bh + 4:
            self.bar.withdraw()
            self.aside_until = time.time() + 2.5

    # ---------------------------------------------------------------- the pointer and the drawings

    def move_halo(self, at, seconds=None):
        x, y = self.px(at)
        start = self.halo_at or (x, y)
        d = math.hypot(x - start[0], y - start[1]) if self.halo_at else self.W / 3
        g = seconds if seconds is not None else GLIDE.get(self.speed, 0.5) * (0.35 + 0.65 * min(d / self.W, 1))
        t0 = time.time()
        self.halo_until = t0 + 2.5 + g

        def step():
            f = 1 if g <= 0 else min((time.time() - t0) / g, 1)
            e = f * f * (3 - 2 * f)
            self.halo_at = (start[0] + (x - start[0]) * e, start[1] + (y - start[1]) * e)
            self.draw_halo()
            if f < 1:
                self.root.after(16, step)
            else:
                self.root.after(int((self.halo_until - time.time()) * 1000) + 20, self.draw_halo)
        step()
        return g

    def draw_halo(self):
        self.cv.delete("halo")
        if not self.halo_at or time.time() > self.halo_until:
            return
        x, y, k = *self.halo_at, self.k
        for r, w, col in ((22, 5, "#7ab8ff"), (17, 2, "#3d8ef0")):
            self.cv.create_oval(x - r * k, y - r * k, x + r * k, y + r * k, outline=col, width=w * k, tags="halo")

    def ripple(self, at):
        x, y = self.px(at)
        t0 = time.time()

        def step():
            f = (time.time() - t0) / 0.6
            self.cv.delete(tag)
            if f >= 1:
                return
            r = (9 + 20 * f) * self.k
            self.cv.create_oval(x - r, y - r, x + r, y + r, outline="#3c96ff", width=max(1, 2.5 * (1 - f) * self.k), tags=tag)
            self.root.after(16, step)
        tag = f"rip{t0}"
        step()

    def draw_marks(self):
        c, k = self.cv, self.k
        c.delete("mark")
        for m in self.marks.values():
            kind = m.get("kind")
            x, y = self.px(m.get("at") or (500, 500))
            x2, y2 = self.px(m["to"]) if m.get("to") else (x, y)
            col = color(m.get("color"), "#ffffff" if kind in ("note", "label") else "#ff4d4f")
            w = 4 * k
            if kind in ("note", "label"):
                size = {"s": 14, "m": 19, "l": 28, "xl": 42}.get(m.get("size"), 19)
                f = self.font(size)
                plain = kind == "label" or m.get("style") == "plain"
                if plain:
                    c.create_text(x + 1.5 * k, y + 1.5 * k, text=m.get("text", ""), font=f, fill="#000000", width=420 * k, justify="center", tags="mark")
                t = c.create_text(x, y, text=m.get("text", ""), font=f, fill=col, width=420 * k, justify="center", tags="mark")
                if not plain:
                    bx1, by1, bx2, by2 = c.bbox(t)
                    bg = self.rrect(c, bx1 - 14 * k, by1 - 6 * k, bx2 + 14 * k, by2 + 7 * k, 15 * k, fill=color(m.get("background"), "#0c0e14"),
                                    outline="", tags="mark")
                    c.tag_lower(bg, t)
            elif kind == "checklist":
                f, fb = self.font(15, False), self.font(15)
                yy = y + 10 * k
                items = []
                if m.get("title"):
                    items.append(c.create_text(x + 14 * k, yy, text=m["title"], anchor="nw", font=fb, fill="#f2f5fa", tags="mark"))
                    yy += 26 * k
                for it in m.get("items") or []:
                    done = it.get("done")
                    bxx, byy = x + 14 * k, yy + 3 * k
                    items.append(c.create_rectangle(bxx, byy, bxx + 15 * k, byy + 15 * k, outline="#49d17a" if done else "#8a919c",
                                                    fill="#49d17a" if done else "", width=1.5 * k, tags="mark"))
                    if done:
                        c.create_line(bxx + 3.5 * k, byy + 8 * k, bxx + 6.5 * k, byy + 11 * k, bxx + 12 * k, byy + 4 * k,
                                      fill="#0c1a10", width=2 * k, tags="mark")
                    items.append(c.create_text(bxx + 23 * k, yy, text=it.get("text", ""), anchor="nw", width=320 * k, font=f,
                                               fill="#8a919c" if done else "#f2f5fa", tags="mark"))
                    yy = max(yy + 22 * k, c.bbox(items[-1])[3] + 4 * k)
                right = max(c.bbox(i)[2] for i in items) if items else x + 220 * k
                bg = self.rrect(c, x, y, max(right + 14 * k, x + 220 * k), yy + 10 * k, 14 * k, fill="#0c0e14", outline="", tags="mark")
                c.tag_lower(bg, items[0] if items else None)
            elif kind == "circle":
                rx, ry = (abs(x2 - x), abs(y2 - y)) if m.get("to") else (38 * k, 38 * k)
                c.create_oval(x - max(rx, 10), y - max(ry, 10), x + max(rx, 10), y + max(ry, 10), outline=col, width=w, tags="mark")
            elif kind == "box":
                c.create_rectangle(min(x, x2), min(y, y2), max(x, x2, min(x, x2) + 8), max(y, y2, min(y, y2) + 8), outline=col, width=w, tags="mark")
            elif kind in ("arrow", "line", "underline"):
                yy2 = y if kind == "underline" else y2
                c.create_line(x, y, x2, yy2, fill=col, width=w, capstyle="round", tags="mark",
                              **({"arrow": "last", "arrowshape": (16 * k, 18 * k, 7 * k)} if kind == "arrow" else {}))
            elif kind == "highlight":
                c.create_rectangle(min(x, x2) - 4 * k, y - 13 * k, max(x, x2) + 4 * k, y + 13 * k, outline=col, width=3 * k, tags="mark")
            elif kind == "cross":
                r = 16 * k
                c.create_line(x - r, y - r, x + r, y + r, fill=col, width=w, capstyle="round", tags="mark")
                c.create_line(x + r, y - r, x - r, y + r, fill=col, width=w, capstyle="round", tags="mark")
            elif kind == "check":
                r = 16 * k
                c.create_line(x - r, y, x - r / 3, y + r * 0.7, x + r, y - r * 0.8, fill=col, width=w, capstyle="round", joinstyle="round", tags="mark")
            elif kind == "dot":
                c.create_oval(x - 7 * k, y - 7 * k, x + 7 * k, y + 7 * k, fill=col, outline="", tags="mark")
        c.tag_raise("halo")

    # ---------------------------------------------------------------- the test's look at it

    def report(self):
        out = {"marks": len(self.marks), "items": len(self.cv.find_withtag("mark")), "bar": list(getattr(self, "bar_rect", ())),
               "size": [self.W, self.H], "state": self.state, "mine": self.mine, "heard": self.heard, "voice": self.voice}
        if WIN:
            from ctypes import wintypes
            u = ctypes.windll.user32
            u.WindowFromPoint.restype = wintypes.HWND
            u.WindowFromPoint.argtypes = (wintypes.POINT,)
            u.GetAncestor.restype = wintypes.HWND
            u.GetAncestor.argtypes = (wintypes.HWND, ctypes.c_uint)
            out["ink"] = self._hwnd(self.ink)
            hit = u.WindowFromPoint(wintypes.POINT(self.W // 2, self.H // 2))  # on the note in the middle
            out["under_note"] = int(u.GetAncestor(hit, 2) or 0) if hit else 0  # GA_ROOT
            out["ink_ex"] = u.GetWindowLongW(self._hwnd(self.ink), GWL_EXSTYLE)
            out["bar_ex"] = u.GetWindowLongW(self._hwnd(self.bar), GWL_EXSTYLE)
            try:
                from PIL import ImageGrab
                ImageGrab.grab(include_layered_windows=True).save(self.selftest + ".png")
            except Exception as e:  # noqa: BLE001
                out["grab_error"] = str(e)
        with open(self.selftest, "w", encoding="utf-8") as f:
            json.dump(out, f)
        self.root.destroy()


def main():
    ap = argparse.ArgumentParser(description="Prism's Computer bar on Windows")
    ap.add_argument("--base", required=True, help="Prism's address, e.g. http://127.0.0.1:8420")
    ap.add_argument("--kind", default="desktop")
    ap.add_argument("--shortcut", default="Ctrl+Space")
    ap.add_argument("--selftest", default="", help=argparse.SUPPRESS)
    ap.add_argument("--mic-file", default="", help=argparse.SUPPRESS)  # a 16 kHz WAV instead of the microphone (tests)
    ap.add_argument("--listen-now", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    bar = Bar(a.base, a.kind, a.shortcut, a.selftest, a.mic_file, a.listen_now)
    log("showing over", f"{bar.W}x{bar.H}")
    bar.root.mainloop()


if __name__ == "__main__":
    main()
