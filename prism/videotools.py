"""ffmpeg helpers for video work: a clip's last frame, joining clips, length.

Uses ffmpeg here, or the host's when Prism runs in a container without it.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

from . import procs


def _cmd(tool: str, args: list[str]) -> list[str]:
    return [tool, *args] if shutil.which(tool) else procs.host_cmd([tool, *args])


async def run(tool: str, args: list[str], timeout: float = 900) -> str:
    proc = await asyncio.create_subprocess_exec(*_cmd(tool, args), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        proc.kill()
        raise
    if proc.returncode:
        raise RuntimeError(f"{tool} failed: {err.decode(errors='replace').strip()[-600:]}")
    return out.decode(errors="replace")


async def duration(video: Path) -> float | None:
    try:
        out = await run("ffprobe", ["-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)], 30)
        return round(float(out.strip().splitlines()[-1]), 2)
    except Exception:
        return None


async def size(video: Path) -> tuple[int | None, int | None]:
    try:
        out = await run("ffprobe", ["-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                                    "-of", "csv=p=0:s=x", str(video)], 30)
        w, h = out.strip().splitlines()[0].split("x")[:2]
        return int(w), int(h)
    except Exception:
        return None, None


async def last_frame(video: Path, dest: Path) -> Path:
    """The clip's final frame as a PNG: seek near the end and keep overwriting one image."""
    dest.unlink(missing_ok=True)
    await run("ffmpeg", ["-y", "-v", "error", "-sseof", "-0.6", "-i", str(video), "-update", "1", str(dest)], 120)
    if not dest.exists():  # very short clips: decode the whole thing
        await run("ffmpeg", ["-y", "-v", "error", "-i", str(video), "-update", "1", str(dest)], 300)
    if not dest.exists():
        raise RuntimeError("couldn't read the clip's last frame")
    return dest


async def join(clips: list[Path], dest: Path) -> Path:
    """Join clips end to end: a stream copy when they match (fast, lossless), else re-encode."""
    if len(clips) == 1:
        shutil.copy2(clips[0], dest)
        return dest
    lst = dest.with_suffix(".txt")
    lst.write_text("".join(f"file '{c.resolve().as_posix()}'\n" for c in clips), encoding="utf-8")
    tmp = dest.with_name(dest.stem + ".part" + dest.suffix)
    try:
        try:
            await run("ffmpeg", ["-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy",
                                 "-movflags", "+faststart", str(tmp)])
        except RuntimeError:
            await run("ffmpeg", ["-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c:v", "libx264", "-crf", "18",
                                 "-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(tmp)])
        tmp.replace(dest)
    finally:
        lst.unlink(missing_ok=True)
        tmp.unlink(missing_ok=True)
    return dest
