"""Let an AI use the computer: see the screen live and move the mouse and type, like a person would.

Three screens share one interface:
  - "desktop": this computer. On Windows it's done in-process (windows.py); on Linux it goes through the
    desktop's remote-desktop portal with a small helper on the host (linux.py + engines/screen_portal.py).
  - "practice": a pretend computer in a headless browser (practice.py), for trying it out safely and for tests.

Coordinates given to a Screen are pixels of that screen. pilot.py turns the model's 0-1000 coordinates
into these and drives the loop.
"""

from __future__ import annotations

import asyncio
import io
import math
import os
import time

from .. import system

# key names the model may use -> one canonical name each
KEY_ALIASES = {
    "control": "ctrl", "ctl": "ctrl", "cmd": "super", "command": "super", "win": "super", "windows": "super", "meta": "super",
    "option": "alt", "return": "enter", "escape": "esc", "del": "delete", "pgup": "pageup", "page_up": "pageup",
    "pgdn": "pagedown", "page_down": "pagedown", "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
    "spacebar": "space", "ins": "insert", "prtsc": "printscreen", "print": "printscreen", "bksp": "backspace", "back": "backspace",
    "plus": "+", "minus": "-", "altgr": "alt",
}
NAMED_KEYS = {"ctrl", "alt", "shift", "super", "enter", "esc", "tab", "backspace", "delete", "space", "up", "down", "left",
              "right", "home", "end", "pageup", "pagedown", "insert", "printscreen", "menu", "capslock",
              *(f"f{i}" for i in range(1, 13))}
MODIFIERS = ("ctrl", "alt", "shift", "super")


PAINT = {"paint", "ms paint", "mspaint", "microsoft paint", "a paint app", "paint app", "a paint program", "paint program", "prism paint"}


def paint_url() -> str:
    """Prism's own little paint program (web/paint.html), for a computer that has none."""
    return bar_url("").replace("overlay.html?kind=", "paint.html") if os.environ.get("PRISM_PORT") else ""


def bar_url(kind: str) -> str:
    """Where Prism serves the Computer bar (web/overlay.html) for a screen; empty when it's turned off."""
    from .. import config
    port = os.environ.get("PRISM_PORT")
    if not port or (kind and not config.get("computer_bar", True)):
        return ""
    host = os.environ.get("PRISM_HOST") or "127.0.0.1"
    host = "127.0.0.1" if host in ("0.0.0.0", "::", "localhost") else host
    return f"http://{'[' + host + ']' if ':' in host else host}:{port}/static/overlay.html?kind={kind}"


def parse_keys(combo: str) -> list[str]:
    """'Ctrl+Shift+S' -> ['ctrl', 'shift', 's']. A lone '+' is the plus key."""
    combo = (combo or "").strip()
    if not combo:
        raise ValueError("no keys given")
    if combo == "+":
        return ["+"]
    parts = [p.strip() for p in combo.replace(" + ", "+").split("+")]
    if combo.endswith("++"):
        parts = parts[:-2] + ["+"]
    keys = []
    for p in parts:
        if not p:
            continue
        k = KEY_ALIASES.get(p.lower(), p.lower() if len(p) > 1 else p)
        if len(k) > 1 and k not in NAMED_KEYS:
            raise ValueError(f"unknown key '{p}'")
        keys.append(k)
    if not keys:
        raise ValueError("no keys given")
    if len(keys) > 1:  # a shortcut: ctrl+S is the S key with ctrl, not ctrl+shift+s
        keys = [k.lower() if len(k) == 1 else k for k in keys]
    return keys


class ScreenError(Exception):
    pass


class Screen:
    """What every screen can do. Subclasses fill in the _methods."""

    kind = "desktop"
    label = "This computer"
    takeover_hint = "Move your mouse to take over."

    def __init__(self):
        self.pointer: tuple[float, float] | None = None  # where we last put it
        self.size: tuple[int, int] = (0, 0)
        self.last_used = time.time()

    # ---- to implement
    async def connect(self) -> dict: ...
    async def disconnect(self) -> None: ...
    async def status(self) -> dict: ...
    async def frame(self, fresh: float = 0.0) -> bytes:  # JPEG of the whole screen
        raise NotImplementedError

    async def _move(self, x: float, y: float) -> None: ...
    async def _button(self, button: str, down: bool) -> None: ...
    async def _scroll(self, dx: int, dy: int) -> None: ...
    async def _key(self, key: str, down: bool) -> None: ...
    async def _text(self, text: str) -> None: ...

    async def state(self) -> dict:
        """{"cursor": [x, y] | None, "user_moved_ago": s | None, "stop_ago": s | None, "windows": [...]}"""
        return {"cursor": None, "user_moved_ago": None, "stop_ago": None, "windows": []}

    async def focus(self, wid: str) -> bool:
        return False

    async def open(self, target: str) -> str:
        raise ScreenError("Opening apps by name isn't available on this screen.")

    # ---- shared behaviour

    def touch(self):
        self.last_used = time.time()

    async def glide(self, x: float, y: float, seconds: float, check=None):
        """Move the pointer to (x, y) along an eased path, so you can follow it."""
        self.touch()
        w, h = self.size
        x, y = min(max(x, 0), max(w - 1, 0)), min(max(y, 0), max(h - 1, 0))
        start = self.pointer
        if start is None:
            st = await self.state()
            start = tuple(st["cursor"]) if st.get("cursor") else None
        if not start or seconds <= 0:
            await self._move(x, y)
            self.pointer = (x, y)
            return
        x0, y0 = start
        steps = max(2, int(seconds * 60))
        t0 = time.perf_counter()
        for i in range(1, steps + 1):
            t = i / steps
            e = t * t * (3 - 2 * t)  # smoothstep
            px, py = x0 + (x - x0) * e, y0 + (y - y0) * e
            await self._move(px, py)
            self.pointer = (px, py)
            if check and i % 6 == 0 and await check():
                return
            wait = t0 + seconds * t - time.perf_counter()
            if wait > 0:
                await asyncio.sleep(wait)
        self.pointer = (x, y)

    async def click(self, button: str = "left", count: int = 1):
        self.touch()
        for i in range(max(1, min(count, 3))):
            await self._button(button, True)
            await asyncio.sleep(0.03)
            await self._button(button, False)
            if i < count - 1:
                await asyncio.sleep(0.07)

    async def drag_to(self, x: float, y: float, seconds: float):
        await self._button("left", True)
        await asyncio.sleep(0.04)
        await self.glide(x, y, max(seconds, 0.1))
        await asyncio.sleep(0.05)  # so what's under it notices before the button comes up
        await self._button("left", False)

    async def scroll(self, dx: int, dy: int):
        """dy > 0 scrolls down. One unit is one notch of a mouse wheel."""
        self.touch()
        for _ in range(abs(dy)):
            await self._scroll(0, 1 if dy > 0 else -1)
            await asyncio.sleep(0.02)
        for _ in range(abs(dx)):
            await self._scroll(1 if dx > 0 else -1, 0)
            await asyncio.sleep(0.02)

    async def press(self, keys: list[str]):
        self.touch()
        for k in keys:
            await self._key(k, True)
            await asyncio.sleep(0.02)
        for k in reversed(keys):
            await self._key(k, False)
            await asyncio.sleep(0.02)

    async def type_text(self, text: str, cps: float = 0):
        """Type text. cps 0 types as fast as the screen takes it; otherwise about that many letters a second."""
        self.touch()
        if cps <= 0:
            await self._text(text)
            return
        for ch in text:
            await self._text(ch)
            await asyncio.sleep(1 / cps)


def draw_pointer(jpeg_or_img, xy, scale: float = 1.0, quality: int = 82) -> bytes:
    """Draw an arrow pointer onto a screenshot that was taken without one."""
    from PIL import Image, ImageDraw
    img = jpeg_or_img if isinstance(jpeg_or_img, Image.Image) else Image.open(io.BytesIO(jpeg_or_img)).convert("RGB")
    if xy:
        x, y = xy[0] * scale, xy[1] * scale
        s = max(0.7, img.width / 1600)
        pts = [(0, 0), (0, 17), (4.5, 13), (8, 20.5), (10.5, 19.5), (7.2, 12.2), (13, 12.2)]
        poly = [(x + px * s, y + py * s) for px, py in pts]
        d = ImageDraw.Draw(img)
        d.polygon(poly, fill=(255, 255, 255), outline=(0, 0, 0))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality)
    return out.getvalue()


def resize_jpeg(jpeg: bytes, max_side: int, quality: int = 80) -> tuple[bytes, tuple[int, int]]:
    """A smaller copy (for the model, or a phone watching), and its size."""
    from PIL import Image
    img = Image.open(io.BytesIO(jpeg))
    w, h = img.size
    if max(w, h) <= max_side:
        return jpeg, (w, h)
    f = max_side / max(w, h)
    img = img.convert("RGB").resize((max(1, round(w * f)), max(1, round(h * f))), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality)
    return out.getvalue(), img.size


_screens: dict[str, Screen] = {}


def available() -> dict:
    """Which screens this computer can offer, and why not when it can't."""
    out = {"practice": {"ok": True}}
    if system.WINDOWS:
        out["desktop"] = {"ok": True, "how": "windows"}
    else:
        from . import linux
        out["desktop"] = linux.support()
    return out


def get(kind: str) -> Screen:
    kind = "practice" if kind == "practice" else "desktop"
    if kind not in _screens:
        if kind == "practice":
            from .practice import PracticeScreen
            _screens[kind] = PracticeScreen()
        elif system.WINDOWS:
            from .windows import WindowsScreen
            _screens[kind] = WindowsScreen()
        else:
            from .linux import PortalScreen
            _screens[kind] = PortalScreen()
    return _screens[kind]


async def close_all():
    for s in list(_screens.values()):
        try:
            await s.disconnect()
            if hasattr(s, "quit_helper"):
                await s.quit_helper()
        except Exception:  # noqa: BLE001
            pass


def distance(a, b) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])
