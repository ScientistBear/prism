"""This computer, on Windows: screenshots with PIL and mouse and keyboard with SendInput, in-process.

Prism runs in your own Windows session (started from its shortcut), so it can see and use the desktop
directly. Apps running as administrator ignore input from programs that aren't (Windows' UIPI rule).
"""

from __future__ import annotations

import asyncio
import ctypes
import glob
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

from .. import config
from . import PAINT, Screen, ScreenError, draw_pointer

log = logging.getLogger("prism.computer")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

try:  # coordinates and screenshots in real pixels, whatever the display scaling
    ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
except (OSError, AttributeError):
    try:
        user32.SetProcessDPIAware()
    except (OSError, AttributeError):
        pass

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetForegroundWindow.restype = wintypes.HWND
user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
user32.VkKeyScanW.restype = ctypes.c_short

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSE = {("left", True): 0x0002, ("left", False): 0x0004, ("right", True): 0x0008, ("right", False): 0x0010,
         ("middle", True): 0x0020, ("middle", False): 0x0040}
WHEEL, HWHEEL = 0x0800, 0x1000
KEYUP, UNICODE, EXTENDED = 0x0002, 0x0004, 0x0001
VK = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "super": 0x5B, "enter": 0x0D, "esc": 0x1B, "tab": 0x09, "backspace": 0x08,
      "delete": 0x2E, "space": 0x20, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "home": 0x24, "end": 0x23,
      "pageup": 0x21, "pagedown": 0x22, "insert": 0x2D, "printscreen": 0x2C, "menu": 0x5D, "capslock": 0x14,
      **{f"f{i}": 0x70 + i - 1 for i in range(1, 13)}}
MASK_KEY = 0xE8  # an unassigned virtual key: nothing reacts to it
EXTENDED_KEYS = {"delete", "up", "down", "left", "right", "home", "end", "pageup", "pagedown", "insert", "super", "menu"}


def _send(*inputs: INPUT):
    arr = (INPUT * len(inputs))(*inputs)
    if user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)) != len(inputs):
        raise ScreenError("Windows didn't take the input (is a program running as administrator in front?)")


def _mouse(flags: int, data: int = 0) -> INPUT:
    return INPUT(INPUT_MOUSE, _U(mi=MOUSEINPUT(0, 0, ctypes.c_ulong(data & 0xFFFFFFFF).value, flags, 0, 0)))


def _kb(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    return INPUT(INPUT_KEYBOARD, _U(ki=KEYBDINPUT(vk, scan, flags, 0, 0)))


def _cursor() -> tuple[int, int]:
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def _window_list() -> list[dict]:
    out = []
    fg = user32.GetForegroundWindow()
    dwm = ctypes.WinDLL("dwmapi")
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):  # GW_OWNER
            return True
        if user32.GetWindowLongW(hwnd, -20) & 0x80:  # WS_EX_TOOLWINDOW
            return True
        cloaked = wintypes.DWORD()
        dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        if cloaked.value:
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if not n:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        out.append({"id": str(int(hwnd)), "title": buf.value, "app": "", "x": r.left, "y": r.top, "w": r.right - r.left,
                    "h": r.bottom - r.top, "active": hwnd == fg, "minimized": bool(user32.IsIconic(hwnd))})
        return True
    user32.EnumWindows(EnumProc(each), 0)
    return out


def _start_menu_apps() -> list[Path]:
    roots = [os.environ.get("ProgramData", r"C:\ProgramData"), os.environ.get("APPDATA", "")]
    out = []
    for r in roots:
        if r:
            out += [Path(p) for p in glob.glob(str(Path(r) / "Microsoft/Windows/Start Menu/Programs/**/*.lnk"), recursive=True)]
    return out


class WindowsScreen(Screen):
    label = "This computer"
    takeover_hint = "Move your mouse to take over, or press Esc twice to stop."

    def __init__(self):
        super().__init__()
        self.live = False
        self.injected_at = 0.0
        self.esc_injected_at = 0.0
        self.user_moved_at = 0.0
        self.stop_at = 0.0
        self.esc_at = 0.0
        self._watch: threading.Thread | None = None
        self.bar: subprocess.Popen | None = None

    def _measure(self):
        self.size = (user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))  # the main display

    def _watcher(self):
        """Notice you moving the mouse (to take over) or pressing Esc twice (to stop: once is for the apps)."""
        esc_was = False
        while self.live:
            now = time.time()
            if self.pointer is not None and now - self.injected_at > 0.25:
                x, y = _cursor()
                if abs(x - self.pointer[0]) > 6 or abs(y - self.pointer[1]) > 6:
                    self.user_moved_at = now
                    self.pointer = (x, y)
            esc = bool(user32.GetAsyncKeyState(VK["esc"]) & 0x8000)
            if esc and not esc_was and now - self.esc_injected_at > 0.6:
                if now - self.esc_at < 1.0:
                    self.stop_at = now
                    self.esc_at = 0.0
                else:
                    self.esc_at = now
            esc_was = esc
            time.sleep(0.05)

    async def connect(self) -> dict:
        self._measure()
        if not self.size[0]:
            raise ScreenError("Windows didn't report a screen (is Prism running in a signed-in desktop session?)")
        if not self.live:
            self.live = True
            self._watch = threading.Thread(target=self._watcher, daemon=True)
            self._watch.start()
        self.show_bar()
        self.touch()
        return await self.status()

    def bar_on(self) -> bool:
        return bool(self.bar and self.bar.poll() is None)

    def show_bar(self):
        """The Computer bar over the desktop (overlay_win.py), while the screen is shared."""
        from . import bar_url
        url = bar_url("desktop")
        if self.bar_on() or not url:
            return
        py = Path(sys.executable)
        if (py.parent / "pythonw.exe").exists():
            py = py.parent / "pythonw.exe"  # no console window
        logf = open(config.LOGS_DIR / "screen-bar.log", "ab")
        try:
            self.bar = subprocess.Popen([str(py), "-m", "prism.computer.overlay_win", "--base", url.split("/static/")[0],
                                         "--shortcut", str(config.get("computer_shortcut") or "")],
                                        cwd=str(Path(__file__).resolve().parents[2]), stdout=logf, stderr=logf,
                                        stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            log.warning("computer bar: %s", e)

    def hide_bar(self):
        if self.bar_on():
            self.bar.terminate()
        self.bar = None

    async def disconnect(self):
        self.live = False
        self.hide_bar()
        self.pointer = None

    async def status(self) -> dict:
        if not self.size[0]:
            self._measure()
        return {"state": "live" if self.live else "idle", "size": list(self.size), "error": "", "windows": True, "how": "windows",
                "bar": self.bar_on()}

    async def frame(self, fresh: float = 0.0) -> bytes:
        from PIL import ImageGrab

        def grab():
            img = ImageGrab.grab(include_layered_windows=self.bar_on())  # the bar and its drawings are layered windows
            if img.size != self.size:
                self._measure()
            return draw_pointer(img.convert("RGB"), _cursor())
        self.touch()
        try:
            return await asyncio.to_thread(grab)
        except OSError as e:
            raise ScreenError(f"Windows didn't give a screenshot ({e}). The screen may be locked.") from None

    async def state(self) -> dict:
        moved = time.time() - self.user_moved_at if self.user_moved_at else None
        stop = time.time() - self.stop_at if self.stop_at else None
        wins = await asyncio.to_thread(_window_list)
        return {"cursor": list(_cursor()), "user_moved_ago": moved, "stop_ago": stop, "windows": wins}

    async def _move(self, x, y):
        self.injected_at = time.time()
        user32.SetCursorPos(int(round(x)), int(round(y)))

    async def _button(self, button, down):
        self.injected_at = time.time()
        _send(_mouse(MOUSE[(button, down)]))

    async def _scroll(self, dx, dy):
        self.injected_at = time.time()
        if dy:
            _send(_mouse(WHEEL, -120 * dy))
        if dx:
            _send(_mouse(HWHEEL, 120 * dx))

    async def _key(self, key, down):
        if key == "esc":
            self.esc_injected_at = time.time()
        if key in VK:
            _send(_kb(VK[key], 0, (0 if down else KEYUP) | (EXTENDED if key in EXTENDED_KEYS else 0)))
            return
        if len(key) != 1:
            raise ScreenError(f"unknown key '{key}'")
        vk = user32.VkKeyScanW(ord(key))
        if vk == -1:  # not on this keyboard layout: type it instead
            if down:
                await self._text(key)
            return
        _send(_kb(vk & 0xFF, 0, 0 if down else KEYUP))

    async def _text(self, text):
        ins = []
        for ch in text.replace("\r\n", "\n"):
            if ch == "\n":
                ins += [_kb(VK["enter"]), _kb(VK["enter"], 0, KEYUP)]
                continue
            data = ch.encode("utf-16-le")  # one or two UTF-16 code units
            for i in range(0, len(data), 2):
                code = int.from_bytes(data[i:i + 2], "little")
                ins += [_kb(0, code, UNICODE), _kb(0, code, UNICODE | KEYUP)]
        for i in range(0, len(ins), 64):
            _send(*ins[i:i + 64])

    async def focus(self, wid: str) -> bool:
        hwnd = int(wid)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        # Windows only lets the program you last used bring windows forward, and holding Alt counts as using it. A lone
        # Alt tap would also switch on the window's menu bar (the next keys would go to the menu), so an unused key
        # (0xE8) goes between Alt's press and release, as AutoHotkey does.
        _send(_kb(VK["alt"]))
        try:
            ok = bool(user32.SetForegroundWindow(hwnd))
        finally:
            _send(_kb(MASK_KEY), _kb(MASK_KEY, 0, KEYUP), _kb(VK["alt"], 0, KEYUP))
        await asyncio.sleep(0.05)
        return ok or user32.GetForegroundWindow() == hwnd

    async def open(self, target: str) -> str:
        t = target.strip()
        if "://" in t or t.startswith("www.") or Path(t).expanduser().exists():
            if t.startswith("www."):
                t = "https://" + t
            os.startfile(os.path.expanduser(t))  # noqa: S606 — the user's own computer, at their request
            return f"opened {t}"
        if t.lower() in PAINT:
            t = "mspaint" if shutil.which("mspaint") else "paint"
        want = t.lower()
        apps = _start_menu_apps()
        hit = (next((a for a in apps if a.stem.lower() == want), None)
               or next((a for a in apps if a.stem.lower().startswith(want)), None)
               or next((a for a in apps if want in a.stem.lower()), None))
        if hit:
            os.startfile(str(hit))  # noqa: S606
            return f"started {hit.stem}"
        exe = shutil.which(t)
        if exe:
            os.startfile(exe)  # noqa: S606
            return f"started {Path(exe).stem}"
        raise ScreenError(f"no app called '{target}' is installed")
