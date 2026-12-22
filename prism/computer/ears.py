"""Where you stop talking, from 16 kHz 16-bit mono sound: the same rule for both bars (the page has it in JavaScript).

Only the standard library: engines/screen_overlay.py uses it with the desktop's own Python."""

from __future__ import annotations

import array
import io
import math
import sys
import wave


class Ears:
    """Listens for one thing you say, or (keep) for one after another: next() after each."""

    RATE = 16000

    def __init__(self, keep: bool = False):
        self.keep, self.floor, self.total = keep, 0.0, 0.0
        self.next()

    def next(self):
        self.pcm = bytearray()
        self.t, self.spoke, self.last_voice, self.voiced = 0.0, False, 0.0, 0.0

    def feed(self, chunk: bytes) -> tuple[float, bool]:
        """The level (0-1) and whether you're done (with `spoke` saying if there's anything to send)."""
        a = array.array("h")
        a.frombytes(chunk[: len(chunk) // 2 * 2])
        if sys.byteorder == "big":
            a.byteswap()
        if not a:
            return 0.0, False
        self.pcm += chunk
        v = math.sqrt(sum(x * x for x in a) / len(a)) / 32768
        dt = len(a) / self.RATE
        self.t += dt
        self.total += dt
        if self.total < 0.35:
            self.floor = min(max(self.floor, v), 0.015)  # the room's own noise (you may already be talking: capped)
        if v > max(0.012, self.floor * 2.5):
            self.spoke, self.last_voice = True, self.t
            self.voiced += dt
        elif self.keep:
            self.floor += (min(v, 0.03) - self.floor) * 0.05  # it changes: a fan, music next door
        quiet = self.t - self.last_voice
        level = min(1.0, v * 4)
        if not self.keep:
            return level, (self.spoke and quiet > 0.9) or (not self.spoke and self.t > 7) or self.t > 30
        if not self.spoke:
            del self.pcm[:-self.RATE]  # the last half second: the start of a word is quiet
        elif quiet > 0.65 and self.voiced < 0.25:
            self.next()  # a knock or a key press
        return level, self.spoke and (quiet > 0.65 or self.t > 30)

    def wav(self) -> bytes:
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.RATE)
            w.writeframes(bytes(self.pcm))
        return out.getvalue()
