#!/usr/bin/env python3
"""Prism's Computer bar on a Linux (Wayland) desktop.

Shows web/overlay.html (served by Prism) in a see-through layer above every window: the orb and its pill at
the top of the screen, the panel you type into, questions for you, the glow on the AI's pointer and the
notes, arrows and checklists the model draws. Clicks go through to the windows underneath everywhere except
the parts the page marks as clickable; the keyboard is only taken while you type into the panel.

Talking to it: when the page asks, it records the microphone with GStreamer, notices when you stop
talking, and sends the recording to Prism (/api/voice/transcribe); the words go back to the page.

It needs the desktop's own Python with PyGObject, GTK 3, WebKitGTK (4.1) and gtk-layer-shell, so Prism
starts it with /usr/bin/python3 on the host (as it does engines/screen_portal.py) when you share the screen,
and stops it when you stop. On KDE it registers Ctrl+Space (a KWin global shortcut) to open the panel.

    python3 screen_overlay.py --url http://127.0.0.1:8420/static/overlay.html?kind=desktop
"""

from __future__ import annotations

import argparse
import io
import json
import math
import signal
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

import cairo
import dbus
import dbus.service
import gi
from dbus.mainloop.glib import DBusGMainLoop

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("WebKit2", "4.1")
gi.require_version("Gst", "1.0")
from gi.repository import Gdk, Gio, GLib, Gst, Gtk, GtkLayerShell, WebKit2  # noqa: E402

SERVICE = "org.prism.Overlay"
KWIN_SCRIPT = r"""
registerShortcut("PrismComputerBar", "Prism: type to the AI using the computer", "%s", function () {
    callDBus("org.prism.Overlay", "/", "org.prism.Overlay", "Toggle");
});
"""


def log(*a):
    print(time.strftime("%H:%M:%S"), "overlay:", *a, flush=True)


class Recorder:
    """The microphone at 16 kHz mono, until you stop talking (or press again)."""

    RATE = 16000

    def __init__(self, source: str, on_level, on_done):
        self.on_level, self.on_done = on_level, on_done
        self.pcm = bytearray()
        self.t0 = time.time()
        self.floor, self.spoke, self.last_voice, self.finished = 0.0, False, 0.0, False
        caps = f"audio/x-raw,format=S16LE,rate={self.RATE},channels=1"
        self.pipe = Gst.parse_launch(f"{source} ! audioconvert ! audioresample ! {caps} ! "
                                     "level name=lvl interval=100000000 post-messages=true ! appsink name=sink emit-signals=true sync=false")
        self.pipe.get_by_name("sink").connect("new-sample", self._sample)
        bus = self.pipe.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._message)
        self.pipe.set_state(Gst.State.PLAYING)

    def _sample(self, sink):
        buf = sink.emit("pull-sample").get_buffer()
        ok, info = buf.map(Gst.MapFlags.READ)
        if ok:
            self.pcm += bytes(info.data)
            buf.unmap(info)
        return Gst.FlowReturn.OK

    def _message(self, _bus, msg):
        if self.finished:
            return
        if msg.type == Gst.MessageType.ELEMENT and msg.get_structure().get_name() == "level":
            st = msg.get_structure()
            rms_db = st.get_value("rms")[0]
            v = 10 ** (rms_db / 20) if rms_db > -120 else 0.0
            now = st.get_value("stream-time") / 1e9  # the sound's own clock (a test file runs faster than real time)
            if now < 0.35:
                self.floor = min(max(self.floor, v), 0.015)  # the room's own noise (you may already be talking: capped)
            thresh = max(0.012, self.floor * 2.5)
            if v > thresh:
                self.spoke, self.last_voice = True, now
            self.on_level(min(1.0, v * 4))
            if (self.spoke and now - self.last_voice > 1.1) or (not self.spoke and now > 7) or now > 30:
                self.stop()
        elif msg.type == Gst.MessageType.EOS:
            self.stop()
        elif msg.type == Gst.MessageType.ERROR:
            err, _ = msg.parse_error()
            log("microphone:", err.message)
            self.stop(error=f"The microphone didn't work ({err.message})")

    def stop(self, cancel=False, error=""):
        if self.finished:
            return
        self.finished = True
        self.pipe.set_state(Gst.State.NULL)
        self.pipe.get_bus().remove_signal_watch()
        if cancel:
            self.on_done(None, "")
            return
        if error or not self.spoke:
            self.on_done(None, error)
            return
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.RATE)
            w.writeframes(bytes(self.pcm))
        self.on_done(out.getvalue(), "")


class Bar(dbus.service.Object):
    def __init__(self, bus, url: str, shortcut: str, mic: str = ""):
        super().__init__(dbus.service.BusName(SERVICE, bus), "/")
        self.bus = bus
        self.url = url
        self.base = url.split("/static/")[0]
        self.keyboard = False
        self.misses = 0
        self.mic = mic or "pulsesrc"
        self.rec: Recorder | None = None
        self.n_rects = -1

        self.win = Gtk.Window(title="Prism Computer bar")
        if not GtkLayerShell.is_supported():
            raise SystemExit("This desktop doesn't support layer-shell windows (KDE Plasma and most Wayland desktops do).")
        GtkLayerShell.init_for_window(self.win)
        GtkLayerShell.set_namespace(self.win, "prism-computer-bar")
        GtkLayerShell.set_layer(self.win, GtkLayerShell.Layer.OVERLAY)
        for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM, GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(self.win, edge, True)
        GtkLayerShell.set_exclusive_zone(self.win, -1)  # cover the panels too, and don't push windows aside
        GtkLayerShell.set_keyboard_mode(self.win, GtkLayerShell.KeyboardMode.NONE)
        visual = self.win.get_screen().get_rgba_visual()
        if visual:
            self.win.set_visual(visual)
        self.win.set_app_paintable(True)
        self.win.connect("draw", self._clear)
        self.win.connect("destroy", lambda *_: self.quit())

        self.view = WebKit2.WebView()
        self.view.set_background_color(Gdk.RGBA(0, 0, 0, 0))
        st = self.view.get_settings()
        st.set_enable_developer_extras(False)
        st.set_enable_write_console_messages_to_stdout(True)
        mgr = self.view.get_user_content_manager()
        mgr.connect("script-message-received::prism", self._message)
        mgr.register_script_message_handler("prism")
        self.view.connect("load-failed", self._load_failed)
        self.view.connect("decide-policy", self._policy)
        self.win.add(self.view)
        self.view.load_uri(url)
        self.win.show_all()
        self.set_regions([])  # nothing takes clicks until the page says what does

        self.shortcut = self._register_shortcut(shortcut)
        GLib.timeout_add_seconds(10, self._watch)

    # ---------------------------------------------------------------- drawing and input

    @staticmethod
    def _clear(_w, cr):
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        return False

    def set_regions(self, rects):
        region = cairo.Region([cairo.RectangleInt(int(x), int(y), max(1, int(w)), max(1, int(h))) for x, y, w, h in rects]) \
            if rects else cairo.Region()
        gw = self.win.get_window()
        if gw:
            self.win.input_shape_combine_region(region)

    def set_keyboard(self, on: bool):
        if on == self.keyboard:
            return
        self.keyboard = on
        GtkLayerShell.set_keyboard_mode(self.win, GtkLayerShell.KeyboardMode.EXCLUSIVE if on else GtkLayerShell.KeyboardMode.NONE)
        if on:
            self.win.present()
            self.view.grab_focus()

    def _message(self, _mgr, result):
        try:
            v = result.get_js_value() if hasattr(result, "get_js_value") else result
            msg = json.loads(v.to_string())
        except Exception as e:  # noqa: BLE001
            log("bad message:", e)
            return
        t = msg.get("type")
        if t == "regions":
            rects = msg.get("rects") or []
            if len(rects) != self.n_rects:
                self.n_rects = len(rects)
                log("clickable areas:", rects)
            self.set_regions(rects)
        elif t == "keyboard":
            self.set_keyboard(bool(msg.get("on")))
        elif t == "open":
            url = str(msg.get("url") or "")
            if url.startswith(("http://127.0.0.1", "http://localhost")):
                Gio.AppInfo.launch_default_for_uri(url, None)
        elif t == "lost":
            self.misses = max(self.misses, 1)
        elif t == "listen":
            self.listen(bool(msg.get("on")), bool(msg.get("cancel")))

    # ---------------------------------------------------------------- talking to it

    def js(self, code: str):
        self.view.evaluate_javascript(code, -1, None, None, None, None, None)

    def listen(self, on: bool, cancel: bool = False):
        if on and not self.rec:
            try:
                self.rec = Recorder(self.mic, lambda v: self.js(f"window.prismLevel && window.prismLevel({v:.3f})"), self._heard)
                log("listening")
            except GLib.Error as e:
                log("no microphone:", e.message)
                self.js(f"window.prismHeard('', {json.dumps('No microphone: ' + e.message)})")
        elif not on and self.rec:
            self.rec.stop(cancel=cancel)

    def _heard(self, wav: bytes | None, error: str):
        self.rec = None
        if not wav:
            self.js(f"window.prismHeard('', {json.dumps(error)})" if error else "window.prismListening('idle')")
            return
        self.js("window.prismListening('hearing')")

        def send():
            text, err = "", ""
            try:
                req = urllib.request.Request(self.base + "/api/voice/transcribe", data=wav, method="POST",
                                             headers={"Content-Type": "audio/wav"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    text = json.loads(r.read()).get("text", "")
            except urllib.error.HTTPError as e:
                try:
                    err = json.loads(e.read()).get("detail") or str(e)
                except ValueError:
                    err = str(e)
            except Exception as e:  # noqa: BLE001
                err = f"Prism didn't answer ({e.__class__.__name__})"
            log("heard:", repr(text[:80]), err)
            GLib.idle_add(lambda: (self.js(f"window.prismHeard({json.dumps(text)}, {json.dumps(err)})"), False)[1])
        threading.Thread(target=send, daemon=True).start()

    def _policy(self, _view, decision, kind):
        # the page never leaves itself: links (if any) open in the browser instead
        if kind == WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
            uri = decision.get_navigation_action().get_request().get_uri()
            if uri.split("?")[0] != self.url.split("?")[0] and not uri.startswith("about:"):
                decision.ignore()
                return True
        return False

    def _load_failed(self, _view, _event, uri, err):
        log("couldn't load", uri, err.message if err else "")
        GLib.timeout_add_seconds(3, lambda: (self.view.load_uri(self.url), False)[1])
        return True

    # ---------------------------------------------------------------- Prism going away, the shortcut

    def _watch(self):
        try:
            with urllib.request.urlopen(self.base + "/api/ping", timeout=3) as r:
                r.read()
            self.misses = 0
        except Exception:  # noqa: BLE001
            self.misses += 1
            if self.misses >= 4:  # Prism has been gone for about 40 s
                log("Prism isn't answering: closing")
                self.quit()
                return False
        return True

    def _kwin(self, path="/Scripting"):
        return dbus.Interface(self.bus.get_object("org.kde.KWin", path), "org.kde.kwin.Scripting")

    def _register_shortcut(self, keys: str) -> bool:
        if not keys:
            return False
        try:
            sc = self._kwin()
            try:
                sc.unloadScript("prism-bar")
            except dbus.DBusException:
                pass
            f = Path(tempfile.gettempdir()) / "prism-bar.js"
            f.write_text(KWIN_SCRIPT % keys.replace('"', ""), encoding="utf-8")
            sid = int(sc.loadScript(str(f), "prism-bar", signature="ss"))  # KWin has two loadScripts; dbus-python may guess the other
            for path in (f"/Scripting/Script{sid}", f"/{sid}"):
                try:
                    dbus.Interface(self.bus.get_object("org.kde.KWin", path), "org.kde.kwin.Script").run()
                    log("shortcut", keys)
                    return True
                except dbus.DBusException:
                    continue
        except Exception as e:  # noqa: BLE001 - the bar works without its shortcut
            log("no KWin shortcut:", e)
        return False

    # ---------------------------------------------------------------- D-Bus (the shortcut, and Prism)

    @dbus.service.method(SERVICE)
    def Toggle(self):
        self.view.evaluate_javascript("window.prismToggle && window.prismToggle()", -1, None, None, None, None, None)

    @dbus.service.method(SERVICE)
    def Close(self):
        self.view.evaluate_javascript("window.prismClose && window.prismClose()", -1, None, None, None, None, None)

    @dbus.service.method(SERVICE)
    def Quit(self):
        self.quit()

    def quit(self):
        if self.shortcut:
            try:
                self._kwin().unloadScript("prism-bar")
            except dbus.DBusException:
                pass
            self.shortcut = False
        Gtk.main_quit()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--url", required=True)
    ap.add_argument("--shortcut", default="Ctrl+Space")
    ap.add_argument("--mic", default="", help="a GStreamer source for the microphone (default pulsesrc); for tests, "
                                              "e.g. 'filesrc location=x.wav ! wavparse'")
    a = ap.parse_args()
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    if bus.name_has_owner(SERVICE):  # one bar is enough: ask the old one to go
        try:
            dbus.Interface(bus.get_object(SERVICE, "/"), SERVICE).Quit()
            time.sleep(0.5)
        except dbus.DBusException:
            pass
    Gtk.init(sys.argv[:1])
    Gst.init(None)
    bar = Bar(bus, a.url, a.shortcut, a.mic)
    try:
        gi.require_version("GLibUnix", "2.0")
        from gi.repository import GLibUnix
        add = GLibUnix.signal_add
    except (ValueError, ImportError):
        add = GLib.unix_signal_add
    for sig in (signal.SIGTERM, signal.SIGINT):
        add(GLib.PRIORITY_DEFAULT, sig, lambda *_: (bar.quit(), False)[1])
    log("showing", a.url)
    Gtk.main()


if __name__ == "__main__":
    main()
