"""The screen as live video for the model.

To Qwen a video is a run of frames, each with its time. Ollama takes no video files (it drops them without a
word), so Prism plays the screen to the model itself: every frame is a short message that goes after the ones it
has already seen. Those are never read again, so watching costs one frame at a time (about 0.6 s for a small
one, 1 s for a full one) and by the time you ask, or a step is done, only the words are left to read.
"""

from __future__ import annotations

import base64
import io
import time

SMALL = 480    # a frame's sides while things move; a still screen goes at full size, to point at
SIDES = {"fast": 1152, "sharp": 1440}
MOST = 24      # frames; Ollama keeps 32 places it can go back to
TOLD = ("\n\nThe screen comes as live video: one message for each frame, with its time in seconds. The last frame is the "
        "screen now: it is the screenshot meant here, and the one to point at. The frames before it show what happened. What "
        "you did just before a frame is written with it; every other change was the user or the computer. You see what a line did only in a later frame: after opening "
        "something, stop there and look before you click in it.")


def can_watch(info: dict) -> bool:
    """Models that were taught video as frames with times."""
    return str(info.get("family") or "").lower().startswith("qwen")


def square(jpeg: bytes, side: int) -> tuple[bytes, tuple[int, int]]:
    """The picture stretched to a square. Models that point on a 0-1000 grid often measure both ways by the longer side:
    on a flat picture every Y is then wrong. On a 4096x1440 screen Qwen4 hit 1 of 10 targets as it is and 17 of 20
    stretched; at 16:9 it was 18 and 19 of 20. All frames have to have the same shape, or it starts mixing them up."""
    from PIL import Image
    im = Image.open(io.BytesIO(jpeg))
    side = min(side, max(32, max(im.size) // 32 * 32))
    if im.size == (side, side):
        return jpeg, im.size
    out = io.BytesIO()
    im.convert("RGB").resize((side, side), Image.LANCZOS).save(out, "JPEG", quality=85)
    return out.getvalue(), (side, side)


def _tokens(jpeg: bytes) -> int:
    from PIL import Image
    w, h = Image.open(io.BytesIO(jpeg)).size
    return round(w / 32) * round(h / 32) + 20


class Video:
    def __init__(self):
        self.frames: list[tuple[bytes, dict, int]] = []  # (the picture, its message, tokens)
        self.began = 0.0
        self.did: list[str] = []  # lines done since the last frame

    @property
    def last(self) -> bytes:
        return self.frames[-1][0] if self.frames else b""

    @property
    def tokens(self) -> int:
        return sum(f[2] for f in self.frames)

    def clear(self):
        self.frames = []

    def add(self, jpeg: bytes, room: int, keep: int = 0):
        """The next frame. When there's no more room, all but the last `keep` go (and those are read again)."""
        n = _tokens(jpeg)
        if self.frames and (self.tokens + n > room or len(self.frames) >= MOST):
            self.frames = self.frames[-keep:] if keep else []
        if not self.frames:
            self.began = time.time()
        # after a trim the clock goes on, so the frames that stayed keep their times
        did = f" You did: {'; '.join(self.did[-12:])}." if self.did else ""
        self.did = []
        self.frames.append((jpeg, {"role": "user", "content": f"<{time.time() - self.began:.1f} seconds>{did} The screen now:",
                                   "images": [base64.b64encode(jpeg).decode()]}, n))

    def done(self, what: str):
        """Something it did ("Click OK"), to write with the next frame. In words: positions are in pixels here, and the
        model mixes those with the 0-1000 it points with."""
        if self.did[-1:] != [what]:
            self.did.append(what)

    def drop(self, jpeg: bytes):
        """That last frame wasn't read after all."""
        if self.last is jpeg:
            self.frames.pop()

    def messages(self) -> list[dict]:
        return [f[1] for f in self.frames]
