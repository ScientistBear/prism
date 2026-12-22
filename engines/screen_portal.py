#!/usr/bin/python3
"""Prism's screen helper for Linux desktops on Wayland (KDE Plasma, GNOME).

It runs on the host with the system Python (it needs PyGObject, GStreamer's pipewiresrc and dbus-python,
which every Plasma and GNOME install has) and asks the desktop's remote-desktop portal for the screen and
the mouse and keyboard. The desktop shows its own permission dialog the first time and an indicator while
a session is open; after you allow it once, the portal's restore token reconnects without asking.

On KDE a small KWin script also reports where the pointer really is (so Prism notices when you move the
mouse and hands control back to you), lists the open windows, and can bring one to the front.

HTTP on 127.0.0.1 only:
  GET  /health                     {"ok", "state", "size", "error", ...}
  POST /connect                    open the session (asks the first time); waits until live or refused
  POST /disconnect
  GET  /frame?fresh=ms             the latest frame as JPEG (waits for a newer one when the last is older)
  POST /input   {"events": [...]}  move/button/scroll/key/text, in screen pixels
  GET  /state                      pointer, windows, when you last moved the mouse
  POST /focus   {"id"}             bring a window to the front (KDE)
  POST /open    {"target"}         start an app by name, or open a URL or file
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import dbus
import dbus.service
import gi
from dbus.mainloop.glib import DBusGMainLoop

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SERVICE = "org.prism.Screen"
BTN = {"left": 0x110, "right": 0x111, "middle": 0x112}
MAX_W = 1920  # frames are made at most this wide; Prism scales them further for the model

KWIN_SCRIPT = r"""
var svc = "org.prism.Screen";
var last = 0, pending = false;
function cursor() {
    var now = Date.now();
    if (now - last < 25) { pending = true; return; }
    last = now; pending = false;
    callDBus(svc, "/", svc, "Cursor", workspace.cursorPos.x, workspace.cursorPos.y);
}
function windows() {
    var out = [], list = workspace.stackingOrder;
    for (var i = 0; i < list.length; i++) {
        var w = list[i];
        if (!w.normalWindow || w.skipTaskbar) continue;
        var g = w.frameGeometry;
        out.push({id: String(w.internalId), title: w.caption, app: w.resourceClass, x: g.x, y: g.y, w: g.width, h: g.height,
                  active: w === workspace.activeWindow, minimized: w.minimized});
    }
    callDBus(svc, "/", svc, "Windows", JSON.stringify(out));
}
workspace.cursorPosChanged.connect(cursor);
workspace.windowActivated.connect(windows);
workspace.windowAdded.connect(windows);
workspace.windowRemoved.connect(windows);
registerShortcut("PrismStopComputer", "Prism: stop the AI using the computer", "Meta+Shift+Esc", function () {
    callDBus(svc, "/", svc, "Stop");
});
windows();
cursor();
"""

FOCUS_SCRIPT = r"""
var list = workspace.stackingOrder;
for (var i = 0; i < list.length; i++) {
    if (String(list[i].internalId) === "%s") { list[i].minimized = false; workspace.activeWindow = list[i]; }
}
"""


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


class Helper(dbus.service.Object):
    def __init__(self, bus, data_dir: Path):
        self.bus = bus
        self.data = data_dir
        self.token_file = data_dir / "portal-token"
        self.portal = bus.get_object(PORTAL, PORTAL_PATH)
        self.rd = dbus.Interface(self.portal, "org.freedesktop.portal.RemoteDesktop")
        self.sc = dbus.Interface(self.portal, "org.freedesktop.portal.ScreenCast")
        self.state = "idle"  # idle | asking | live | refused | error
        self.error = ""
        self.session = None
        self.node = 0
        self.size = (0, 0)       # the stream's size in desktop coordinates
        self.origin = (0, 0)     # where that monitor sits on the desktop
        self.frame = None        # latest JPEG
        self.frame_at = 0.0
        self.frame_size = (0, 0)
        self.frame_cond = threading.Condition()
        self.pipeline = None
        self.cursor = None       # (x, y) on the desktop, from KWin
        self.cursor_at = 0.0
        self.injected = None     # where we last put the pointer
        self.injected_at = 0.0
        self.user_moved_at = 0.0
        self.stop_requested_at = 0.0
        self.windows: list = []
        self.kwin = False
        self.connect_done = threading.Event()
        dbus.service.Object.__init__(self, dbus.service.BusName(SERVICE, bus), "/")

    # ---------------------------------------------------------------- KWin reports (D-Bus methods)

    @dbus.service.method(SERVICE, in_signature="ii")
    def Cursor(self, x, y):
        x, y = int(x), int(y)
        now = time.time()
        if self.injected is not None and now - self.injected_at > 0.25:
            ix, iy = self.injected
            if abs(x - ix) > 6 or abs(y - iy) > 6:
                self.user_moved_at = now
        self.cursor, self.cursor_at = (x, y), now

    @dbus.service.method(SERVICE, in_signature="s")
    def Windows(self, data):
        try:
            self.windows = json.loads(str(data))
        except ValueError:
            pass

    @dbus.service.method(SERVICE, in_signature="")
    def Stop(self):
        self.stop_requested_at = time.time()

    # ---------------------------------------------------------------- portal session

    def _request(self, method, *args, options: dict):
        """Call a portal method that answers with a Response signal; return (code, results)."""
        token = "prism" + secrets.token_hex(6)
        sender = self.bus.get_unique_name()[1:].replace(".", "_")
        path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        box = {}
        loop = GLib.MainLoop()

        def on_response(code, results):
            box["r"] = (int(code), results)
            loop.quit()
        m = self.bus.add_signal_receiver(on_response, "Response", "org.freedesktop.portal.Request", PORTAL, path)
        try:
            method(*args, {**options, "handle_token": token})
            GLib.timeout_add_seconds(180, loop.quit)
            loop.run()
        finally:
            m.remove()
        return box.get("r", (2, {}))

    def connect(self):
        if self.state in ("live", "asking"):
            return
        self.state, self.error = "asking", ""
        try:
            code, res = self._request(self.rd.CreateSession, options={"session_handle_token": "prism" + secrets.token_hex(4)})
            if code:
                raise RuntimeError("the desktop wouldn't start a remote-control session")
            self.session = str(res["session_handle"])
            opts = {"types": dbus.UInt32(3), "persist_mode": dbus.UInt32(2)}
            tok = self.token_file.read_text().strip() if self.token_file.exists() else ""
            if tok:
                opts["restore_token"] = tok
            code, _ = self._request(self.rd.SelectDevices, dbus.ObjectPath(self.session), options=opts)
            if code:
                raise RuntimeError("the desktop refused keyboard and mouse access")
            code, _ = self._request(self.sc.SelectSources, dbus.ObjectPath(self.session),
                                    options={"types": dbus.UInt32(1), "multiple": False, "cursor_mode": dbus.UInt32(2)})
            if code:
                raise RuntimeError("the desktop refused to share the screen")
            code, res = self._request(self.rd.Start, dbus.ObjectPath(self.session), "", options={})
            if code == 1:
                self.state, self.error = "refused", "You didn't allow remote control. Start again to be asked again."
                self._close_session()
                return
            if code:
                raise RuntimeError("the desktop couldn't start the session")
            if res.get("restore_token"):
                self.token_file.write_text(str(res["restore_token"]))
            streams = res.get("streams") or []
            if not streams:
                raise RuntimeError("the desktop didn't share a screen")
            node, props = streams[0]
            self.node = int(node)
            self.size = tuple(int(v) for v in props.get("size", (0, 0)))
            self.origin = tuple(int(v) for v in props.get("position", (0, 0)))
            fd = self.sc.OpenPipeWireRemote(dbus.ObjectPath(self.session), {}).take()
            self.bus.add_signal_receiver(self._closed, "Closed", "org.freedesktop.portal.Session", PORTAL, self.session)
            self._start_pipeline(fd)
            self.state = "live"
            log("live:", self.size, "at", self.origin, "node", self.node)
            self._load_kwin_script()
        except Exception as e:  # noqa: BLE001
            log("connect failed:", e)
            self._stop_pipeline()
            self.state, self.error = "error", str(e)
            self._close_session()

    def _closed(self, *_):
        log("the desktop closed the session")
        self._stop_pipeline()
        self.session = None
        if self.state == "live":
            self.state, self.error = "idle", "The remote-control session was ended from the desktop."
        self.stop_requested_at = time.time()

    def _close_session(self):
        if self.session:
            try:
                dbus.Interface(self.bus.get_object(PORTAL, self.session), "org.freedesktop.portal.Session").Close()
            except dbus.DBusException:
                pass
        self.session = None

    def disconnect(self):
        self._stop_pipeline()
        self._close_session()
        self._unload_kwin_script()
        self.state = "idle"

    # ---------------------------------------------------------------- frames

    def _start_pipeline(self, fd: int):
        w, h = self.size
        if w > MAX_W:
            w, h = MAX_W, round(h * MAX_W / w / 2) * 2
        desc = (f"pipewiresrc fd={fd} path={self.node} always-copy=true do-timestamp=true keepalive-time=500 ! "
                f"videorate drop-only=true max-rate=12 ! videoconvert ! videoscale ! video/x-raw,width={w},height={h} ! "
                f"jpegenc quality=82 ! appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false")
        self.pipeline = Gst.parse_launch(desc)
        self.frame_size = (w, h)
        sink = self.pipeline.get_by_name("sink")
        sink.connect("new-sample", self._sample)
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._gst_error)
        self.pipeline.set_state(Gst.State.PLAYING)

    def _gst_error(self, _bus, msg):
        err, dbg = msg.parse_error()
        log("gstreamer:", err, dbg)
        self.error = f"screen capture failed: {err.message}"

    def _sample(self, sink):
        s = sink.emit("pull-sample")
        buf = s.get_buffer()
        ok, info = buf.map(Gst.MapFlags.READ)
        if ok:
            data = bytes(info.data)
            buf.unmap(info)
            with self.frame_cond:
                self.frame, self.frame_at = data, time.time()
                self.frame_cond.notify_all()
        return Gst.FlowReturn.OK

    def _stop_pipeline(self):
        if self.pipeline:
            self.pipeline.set_state(Gst.State.NULL)
            self.pipeline = None

    def get_frame(self, fresh: float) -> bytes | None:
        """A frame taken after (now - fresh). The screen only sends frames when something changes,
        so after a short wait the newest one is still what's on screen."""
        want = time.time() - fresh
        with self.frame_cond:
            if self.frame_at < want:
                self.frame_cond.wait(min(0.4, max(0.05, fresh)))
            return self.frame

    # ---------------------------------------------------------------- input (on the GLib thread)

    def do_input(self, events: list[dict]):
        if self.state != "live" or not self.session:
            raise RuntimeError("not connected")
        s = dbus.ObjectPath(self.session)
        for ev in events:
            t = ev.get("t")
            if t == "move":
                x = min(max(float(ev["x"]), 0), self.size[0] - 1)
                y = min(max(float(ev["y"]), 0), self.size[1] - 1)
                self.rd.NotifyPointerMotionAbsolute(s, {}, dbus.UInt32(self.node), x, y)
                self.injected = (round(x + self.origin[0]), round(y + self.origin[1]))
                self.injected_at = time.time()
            elif t == "button":
                self.rd.NotifyPointerButton(s, {}, BTN.get(ev.get("b", "left"), 0x110), dbus.UInt32(1 if ev.get("down") else 0))
                self.injected_at = time.time()
            elif t == "scroll":
                if ev.get("dy"):
                    self.rd.NotifyPointerAxisDiscrete(s, {}, dbus.UInt32(0), int(ev["dy"]))
                if ev.get("dx"):
                    self.rd.NotifyPointerAxisDiscrete(s, {}, dbus.UInt32(1), int(ev["dx"]))
            elif t == "key":
                self.rd.NotifyKeyboardKeysym(s, {}, int(ev["keysym"]), dbus.UInt32(1 if ev.get("down") else 0))

    # ---------------------------------------------------------------- KWin script (KDE only)

    def _kwin(self, path="/Scripting"):
        return dbus.Interface(self.bus.get_object("org.kde.KWin", path), "org.kde.kwin.Scripting")

    def _run_script(self, source: str, name: str) -> bool:
        try:
            sc = self._kwin()
            try:
                sc.unloadScript(name)
            except dbus.DBusException:
                pass
            f = Path(tempfile.gettempdir()) / f"{name}.js"
            f.write_text(source, encoding="utf-8")
            sid = int(sc.loadScript(str(f), name, signature="ss"))  # KWin has two loadScripts; dbus-python may guess the other
            if sid < 0:
                return False
            for path in (f"/Scripting/Script{sid}", f"/{sid}"):
                try:
                    dbus.Interface(self.bus.get_object("org.kde.KWin", path), "org.kde.kwin.Script").run()
                    return True
                except dbus.DBusException:
                    continue
            return False
        except Exception as e:  # noqa: BLE001 - the screen works without it, so never let it end the session
            log("kwin script:", e)
            return False

    def _load_kwin_script(self):
        self.kwin = self._run_script(KWIN_SCRIPT, "prism-screen")
        log("kwin script:", "loaded" if self.kwin else "not available")

    def _unload_kwin_script(self):
        if self.kwin:
            try:
                self._kwin().unloadScript("prism-screen")
            except dbus.DBusException:
                pass
            self.kwin = False
            self.cursor = None

    def focus(self, wid: str) -> bool:
        if not self.kwin:
            return False
        wid = "".join(c for c in wid if c in "{}-0123456789abcdefABCDEF")
        ok = self._run_script(FOCUS_SCRIPT % wid, "prism-focus")
        GLib.timeout_add(1500, lambda: (self._kwin().unloadScript("prism-focus"), False)[1])
        return ok


# ---------------------------------------------------------------- opening apps

def _desktop_files() -> list[Path]:
    dirs = [Path.home() / ".local/share/applications", Path.home() / ".local/share/flatpak/exports/share/applications",
            Path("/var/lib/flatpak/exports/share/applications")]
    dirs += [Path(d) / "applications" for d in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":") if d]
    out, seen = [], set()
    for d in dirs:
        for f in sorted(glob.glob(str(d / "*.desktop"))):
            if Path(f).name not in seen:
                seen.add(Path(f).name)
                out.append(Path(f))
    return out


def find_app(name: str) -> tuple[Path, str] | None:
    want = name.lower().strip()
    best = None
    for f in _desktop_files():
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        sect = text.split("[Desktop Action")[0]
        if "NoDisplay=true" in sect or "Type=Application" not in sect:
            continue
        title = next((l[5:].strip() for l in sect.splitlines() if l.startswith("Name=")), f.stem)
        names = [title.lower(), f.stem.lower(), f.stem.split(".")[-1].lower()]
        generic = next((l[12:].strip().lower() for l in sect.splitlines() if l.startswith("GenericName=")), "")
        score = 0
        if want in names:
            score = 3
        elif any(n.startswith(want) for n in names):
            score = 2
        elif want in title.lower() or (generic and want in generic):
            score = 1
        if score and (best is None or score > best[0]):
            best = (score, f, title)
    return (best[1], best[2]) if best else None


# what you may call an app that has another name here
ALIASES = {"paint": ("kolourpaint", "pinta", "drawing", "krita", "gimp"), "notepad": ("kate", "kwrite", "text editor", "gedit"),
           "file explorer": ("dolphin", "files", "nautilus"), "explorer": ("dolphin", "files", "nautilus"),
           "file manager": ("dolphin", "files", "nautilus"), "browser": ("firefox", "chrome", "brave", "chromium"),
           "word": ("writer",), "excel": ("calc",), "powerpoint": ("impress",), "task manager": ("system monitor",)}


def find_any(name: str) -> tuple[Path, str] | None:
    hit = find_app(name)
    want = name.lower().removeprefix("microsoft ").removeprefix("ms ").removeprefix("the ").strip()
    want = "paint" if want in ("mspaint", "paint app", "paint program", "a paint app", "a paint program") else want
    return hit or next((h for h in map(find_app, (want, *ALIASES.get(want, ()))) if h), None)


def open_target(target: str) -> str:
    t = target.strip()
    if "://" in t or t.startswith("www.") or t.startswith("/") or t.startswith("~"):
        if t.startswith("www."):
            t = "https://" + t
        subprocess.Popen(["xdg-open", os.path.expanduser(t)], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return f"opened {t}"
    hit = find_any(t)
    if not hit:
        raise RuntimeError(f"no app called '{target}' is installed")
    path, title = hit
    for cmd in (["gio", "launch", str(path)], ["kioclient", "exec", str(path)], ["gtk-launch", path.stem]):
        if shutil.which(cmd[0]):
            subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return f"started {title}"
    raise RuntimeError("no way to start apps here (gio, kioclient and gtk-launch are all missing)")


# ---------------------------------------------------------------- HTTP

def on_main(fn, *args, timeout=200):
    """Run fn on the GLib thread (D-Bus isn't thread-safe) and wait for it."""
    box, done = {}, threading.Event()

    def run():
        try:
            box["r"] = fn(*args)
        except Exception as e:  # noqa: BLE001
            box["e"] = e
        done.set()
        return False
    GLib.idle_add(run)
    if not done.wait(timeout):
        raise TimeoutError("the desktop didn't answer")
    if "e" in box:
        raise box["e"]
    return box.get("r")


def make_handler(h: Helper):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"  # keep-alive: Prism sends a stream of small input requests

        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}") if n else {}

        def _health(self):
            return {"ok": True, "state": h.state, "error": h.error, "size": list(h.size), "frame_size": list(h.frame_size),
                    "kwin": h.kwin, "frame_age": round(time.time() - h.frame_at, 2) if h.frame_at else None,
                    "desktop": os.environ.get("XDG_CURRENT_DESKTOP", "")}

        def do_GET(self):
            u = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path == "/health":
                return self._json(self._health())
            if u.path == "/frame":
                if h.state != "live":
                    return self._json({"error": "not connected"}, 409)
                data = h.get_frame(float(q.get("fresh", 0)) / 1000)
                if not data:
                    return self._json({"error": "no picture yet"}, 503)
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Frame-Age", f"{time.time() - h.frame_at:.3f}")
                self.end_headers()
                self.wfile.write(data)
                return
            if u.path == "/state":
                c = h.cursor
                return self._json({
                    "cursor": [c[0] - h.origin[0], c[1] - h.origin[1]] if c else None,
                    "cursor_age": round(time.time() - h.cursor_at, 2) if c else None,
                    "user_moved_ago": round(time.time() - h.user_moved_at, 2) if h.user_moved_at else None,
                    "stop_ago": round(time.time() - h.stop_requested_at, 2) if h.stop_requested_at else None,
                    "windows": [{**w, "x": w["x"] - h.origin[0], "y": w["y"] - h.origin[1]} for w in h.windows],
                    "kwin": h.kwin, "state": h.state,
                })
            self._json({"error": "not found"}, 404)

        def do_POST(self):
            u = urlsplit(self.path)
            try:
                body = self._body()
                if u.path == "/connect":
                    on_main(h.connect)
                    return self._json(self._health())
                if u.path == "/disconnect":
                    on_main(h.disconnect)
                    return self._json(self._health())
                if u.path == "/input":
                    on_main(h.do_input, body.get("events") or [], timeout=10)
                    return self._json({"ok": True})
                if u.path == "/focus":
                    return self._json({"ok": on_main(h.focus, str(body.get("id", "")), timeout=10)})
                if u.path == "/open":
                    return self._json({"ok": True, "result": open_target(str(body.get("target", "")))})
                if u.path == "/quit":
                    self._json({"ok": True})
                    GLib.idle_add(lambda: (h.disconnect(), loop.quit()))
                    return
            except Exception as e:  # noqa: BLE001
                return self._json({"error": str(e)}, 400)
            self._json({"error": "not found"}, 404)
    return Handler


loop = None


def main():
    global loop
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=7865)
    ap.add_argument("--data", default=str(Path.home() / ".local/share/prism"))
    a = ap.parse_args()
    data = Path(a.data)
    data.mkdir(parents=True, exist_ok=True)
    DBusGMainLoop(set_as_default=True)
    Gst.init(None)
    bus = dbus.SessionBus()
    helper = Helper(bus, data)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(helper))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f"screen helper on 127.0.0.1:{a.port}")
    loop = GLib.MainLoop()
    try:
        loop.run()
    except KeyboardInterrupt:
        pass
    helper.disconnect()


if __name__ == "__main__":
    main()
