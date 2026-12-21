"""This computer, on a Linux desktop: through the desktop's remote-desktop portal.

The portal needs PyGObject, GStreamer and dbus-python, which the system Python of a Plasma or GNOME
desktop has, but Prism's own Python may not (and in a distrobox it isn't even on the right side), so a
small helper (engines/screen_portal.py) runs with the host's /usr/bin/python3 and Prism talks to it over
localhost.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
from pathlib import Path

import httpx

from .. import config, procs
from . import Screen, ScreenError

log = logging.getLogger("prism.computer")

HELPER = Path(__file__).resolve().parents[2] / "engines" / "screen_portal.py"
BAR = Path(__file__).resolve().parents[2] / "engines" / "screen_overlay.py"

KEYSYMS = {
    "ctrl": 0xFFE3, "alt": 0xFFE9, "shift": 0xFFE1, "super": 0xFFEB, "enter": 0xFF0D, "esc": 0xFF1B, "tab": 0xFF09,
    "backspace": 0xFF08, "delete": 0xFFFF, "space": 0x20, "up": 0xFF52, "down": 0xFF54, "left": 0xFF51, "right": 0xFF53,
    "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55, "pagedown": 0xFF56, "insert": 0xFF63, "printscreen": 0xFF61,
    "menu": 0xFF67, "capslock": 0xFFE5, **{f"f{i}": 0xFFBE + i - 1 for i in range(1, 13)},
}


def keysym(key: str) -> int:
    if key in KEYSYMS:
        return KEYSYMS[key]
    if len(key) != 1:
        raise ScreenError(f"unknown key '{key}'")
    if key == "\n":
        return KEYSYMS["enter"]
    if key == "\t":
        return KEYSYMS["tab"]
    cp = ord(key)
    return cp if 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xFF else 0x01000000 + cp


def support() -> dict:
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY") or os.environ.get("DBUS_SESSION_BUS_ADDRESS")):
        return {"ok": False, "why": "There's no desktop session here."}
    return {"ok": True, "how": "portal"}


class PortalScreen(Screen):
    label = "This computer"
    takeover_hint = "Move your mouse to take over, or press Meta+Shift+Esc to stop."

    def __init__(self):
        super().__init__()
        self.port = int(config.get("computer_port") or 7865)
        self.url = f"http://127.0.0.1:{self.port}"
        self.proc: subprocess.Popen | None = None
        self.client = httpx.AsyncClient(base_url=self.url, timeout=10)
        self._health: dict = {}
        self.lock = asyncio.Lock()
        self.bar: subprocess.Popen | None = None

    async def _get(self, path: str, timeout: float = 10) -> httpx.Response:
        try:
            return await self.client.get(path, timeout=timeout)
        except httpx.HTTPError as e:
            raise ScreenError(f"The screen helper isn't answering ({e.__class__.__name__}).") from None

    async def _post(self, path: str, body: dict | None = None, timeout: float = 10) -> dict:
        try:
            r = await self.client.post(path, json=body or {}, timeout=timeout)
        except httpx.HTTPError as e:
            raise ScreenError(f"The screen helper isn't answering ({e.__class__.__name__}).") from None
        d = r.json()
        if r.status_code >= 400:
            raise ScreenError(d.get("error") or r.text)
        return d

    async def _helper_up(self) -> bool:
        try:
            r = await self.client.get("/health", timeout=1.5)
            self._health = r.json()
            return r.status_code == 200
        except Exception:  # noqa: BLE001
            return False

    async def _ensure_helper(self):
        if await self._helper_up():
            return
        py = "/usr/bin/python3"
        if not procs.IN_CONTAINER and not Path(py).exists():
            py = shutil.which("python3") or py
        data = config.DATA / "computer"
        data.mkdir(parents=True, exist_ok=True)
        logf = open(config.LOGS_DIR / "screen.log", "ab")
        self.proc = subprocess.Popen(procs.host_cmd([py, str(HELPER), "--port", str(self.port), "--data", str(data)]),
                                     stdout=logf, stderr=logf, stdin=subprocess.DEVNULL, start_new_session=True)
        for _ in range(40):
            await asyncio.sleep(0.25)
            if await self._helper_up():
                return
            if self.proc.poll() is not None:
                break
        tail = ""
        try:
            tail = (config.LOGS_DIR / "screen.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1]
        except (OSError, IndexError):
            pass
        if "No module named" in tail or "Namespace" in tail:
            raise ScreenError("The screen helper needs the desktop's Python with PyGObject, GStreamer (pipewiresrc) and "
                              f"dbus-python. {tail}")
        raise ScreenError(f"The screen helper didn't start. {tail}".strip())

    async def connect(self) -> dict:
        async with self.lock:
            await self._ensure_helper()
            if self._health.get("state") != "live":
                # the first time, the desktop asks you; this waits until you answer
                self._health = await self._post("/connect", timeout=200)
            if self._health.get("state") != "live":
                raise ScreenError(self._health.get("error") or "The desktop didn't share the screen.")
            self.size = tuple(self._health.get("size") or (0, 0))
            self.touch()
            self.show_bar()
            return await self.status()

    def show_bar(self):
        """The Computer bar over the desktop (engines/screen_overlay.py), while the screen is shared."""
        if self.bar and self.bar.poll() is None:
            return
        from . import bar_url
        url = bar_url("desktop")
        if not url or not os.environ.get("WAYLAND_DISPLAY") and not procs.IN_CONTAINER:
            return
        py = "/usr/bin/python3" if procs.IN_CONTAINER or Path("/usr/bin/python3").exists() else (shutil.which("python3") or "python3")
        logf = open(config.LOGS_DIR / "screen-bar.log", "ab")
        try:
            self.bar = subprocess.Popen(procs.host_cmd([py, str(BAR), "--url", url, "--shortcut",
                                                        str(config.get("computer_shortcut") or "")]),
                                        stdout=logf, stderr=logf, stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            log.warning("computer bar: %s", e)

    def hide_bar(self):
        if self.bar and self.bar.poll() is None:
            self.bar.terminate()
            try:
                self.bar.wait(3)
            except subprocess.TimeoutExpired:
                self.bar.kill()
        self.bar = None
        # it may have been started by an earlier Prism (or through host-spawn, whose process isn't the bar's own)
        subprocess.Popen(procs.host_cmd(["dbus-send", "--session", "--type=method_call", "--dest=org.prism.Overlay", "/",
                                         "org.prism.Overlay.Quit"]), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    async def disconnect(self):
        self.hide_bar()
        if await self._helper_up() and self._health.get("state") == "live":
            await self._post("/disconnect")
        self.pointer = None

    async def status(self) -> dict:
        up = await self._helper_up()
        h = self._health if up else {}
        state = h.get("state") or "idle"
        if state == "live":
            self.size = tuple(h.get("size") or self.size)
        return {"state": "live" if state == "live" else ("asking" if state == "asking" else "idle"),
                "size": list(self.size), "error": h.get("error") or "", "windows": bool(h.get("kwin")),
                "how": "portal", "desktop": h.get("desktop", ""), "bar": bool(self.bar and self.bar.poll() is None)}

    async def frame(self, fresh: float = 0.0) -> bytes:
        r = await self._get(f"/frame?fresh={int(fresh * 1000)}")
        if r.status_code != 200:
            try:
                raise ScreenError(r.json().get("error") or "no picture")
            except ValueError:
                raise ScreenError("no picture") from None
        self.touch()
        return r.content

    async def state(self) -> dict:
        r = await self._get("/state")
        d = r.json()
        return {"cursor": d.get("cursor"), "user_moved_ago": d.get("user_moved_ago"), "stop_ago": d.get("stop_ago"),
                "windows": d.get("windows") or []}

    async def _input(self, *events: dict):
        await self._post("/input", {"events": list(events)})

    async def _move(self, x, y):
        await self._input({"t": "move", "x": x, "y": y})

    async def _button(self, button, down):
        await self._input({"t": "button", "b": button, "down": down})

    async def _scroll(self, dx, dy):
        await self._input({"t": "scroll", "dx": dx, "dy": dy})

    async def _key(self, key, down):
        await self._input({"t": "key", "keysym": keysym(key), "down": down})

    async def _text(self, text):
        evs = []
        for ch in text:
            if ch == "\r":
                continue
            k = keysym(ch)
            evs += [{"t": "key", "keysym": k, "down": True}, {"t": "key", "keysym": k, "down": False}]
        for i in range(0, len(evs), 40):
            await self._input(*evs[i:i + 40])

    async def focus(self, wid: str) -> bool:
        return bool((await self._post("/focus", {"id": wid})).get("ok"))

    async def open(self, target: str) -> str:
        return (await self._post("/open", {"target": target}, timeout=20)).get("result", "")

    async def quit_helper(self):
        if await self._helper_up():
            try:
                await self.client.post("/quit", timeout=3)
            except httpx.HTTPError:
                pass
