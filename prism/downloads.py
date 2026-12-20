"""Download manager: Ollama pulls and multi-connection, resumable file downloads."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

import httpx

from . import config, ollama

log = logging.getLogger("prism.downloads")
MB = 1024 * 1024



def explain_pull_error(ref: str, msg: str) -> str:
    """Turn Ollama's registry errors for Hugging Face pulls into something a person can act on."""
    hf = ref.startswith(("hf.co/", "huggingface.co/"))
    repo = ref.split("/", 1)[-1].split(":")[0] if hf else ref
    if "sharded GGUF" in msg:
        return (f"{repo} is split into several files per quality, and Ollama can only download "
                "single-file GGUFs. Pick a repo whose files aren't split.")
    if hf and any(k in msg for k in ("GatedRepo", "Invalid username or password", "401", "does not match original host")):
        return (f"{repo} is gated: Hugging Face only lets accounts that accepted its terms download it. "
                "Accept them on the model page, add your Ollama key at huggingface.co/settings/keys, "
                "then try again.")
    return msg


@dataclass
class FileItem:
    url: str
    dest: str
    name: str
    size: int = 0
    done: int = 0
    status: str = "queued"


@dataclass
class Job:
    id: str
    kind: str  # ollama | files
    title: str
    ref: str  # model name or template id
    status: str = "queued"  # queued | running | done | error | cancelled
    total: int = 0
    done: int = 0
    speed: float = 0.0
    eta: float | None = None
    error: str = ""
    detail: str = ""
    created: float = field(default_factory=time.time)
    finished: float | None = None
    files: list[FileItem] = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    def public(self) -> dict:
        d = asdict(self)
        d["progress"] = (self.done / self.total) if self.total else (1.0 if self.status == "done" else 0.0)
        return d


class _Speed:
    def __init__(self):
        self.samples: list[tuple[float, int]] = []

    def add(self, done: int) -> float:
        now = time.time()
        self.samples.append((now, done))
        self.samples = [s for s in self.samples if now - s[0] < 5]
        if len(self.samples) < 2:
            return 0.0
        (t0, d0), (t1, d1) = self.samples[0], self.samples[-1]
        return max(0.0, (d1 - d0) / max(t1 - t0, 1e-3))


class Manager:
    def __init__(self):
        self.jobs: dict[str, Job] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.subs: set[asyncio.Queue] = set()
        self.sem = asyncio.Semaphore(2)
        self.on_done: list[Callable[[Job], Awaitable[None] | None]] = []
        self._last_emit: dict[str, float] = {}

    # ---- events
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self.subs.add(q)
        return q

    def unsubscribe(self, q):
        self.subs.discard(q)

    def emit(self, job: Job, force=False):
        now = time.time()
        if not force and now - self._last_emit.get(job.id, 0) < 0.25:
            return
        self._last_emit[job.id] = now
        msg = job.public()
        for q in list(self.subs):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass

    def list(self) -> list[dict]:
        return [j.public() for j in sorted(self.jobs.values(), key=lambda j: -j.created)]

    def active_for(self, ref: str) -> Job | None:
        for j in self.jobs.values():
            if j.ref == ref and j.status in ("queued", "running"):
                return j
        return None

    def cancel(self, job_id: str) -> bool:
        t = self.tasks.get(job_id)
        if t and not t.done():
            t.cancel()
            return True
        return False

    def clear_finished(self):
        for k in [k for k, j in self.jobs.items() if j.status in ("done", "error", "cancelled")]:
            self.jobs.pop(k, None)
            self.tasks.pop(k, None)

    # ---- starting jobs
    def pull_ollama(self, name: str) -> Job:
        existing = self.active_for(name)
        if existing:
            return existing
        job = Job(id=uuid.uuid4().hex[:10], kind="ollama", title=name, ref=name)
        self.jobs[job.id] = job
        self.tasks[job.id] = asyncio.create_task(self._run(job, self._ollama(job)))
        self.emit(job, True)
        return job

    def download_files(self, title: str, ref: str, files: list[dict], meta: dict | None = None) -> Job:
        existing = self.active_for(ref)
        if existing:
            return existing
        job = Job(id=uuid.uuid4().hex[:10], kind="files", title=title, ref=ref, meta=meta or {},
                  files=[FileItem(url=f["url"], dest=f["dest"], name=f.get("name") or Path(f["dest"]).name, size=f.get("size", 0)) for f in files])
        job.total = sum(f.size for f in job.files)
        self.jobs[job.id] = job
        self.tasks[job.id] = asyncio.create_task(self._run(job, self._files(job)))
        self.emit(job, True)
        return job

    async def _run(self, job: Job, coro):
        try:
            async with self.sem:
                job.status = "running"
                self.emit(job, True)
                await coro
            job.status = "done"
            job.done = job.total or job.done
            job.eta = 0
        except asyncio.CancelledError:
            job.status = "cancelled"
        except Exception as e:  # noqa: BLE001
            log.exception("download %s failed", job.title)
            job.status = "error"
            job.error = str(e) or e.__class__.__name__
        finally:
            job.finished = time.time()
            job.speed = 0
            self.emit(job, True)
            if job.status == "done":
                for cb in self.on_done:
                    try:
                        r = cb(job)
                        if asyncio.iscoroutine(r):
                            await r
                    except Exception:
                        log.exception("download callback failed")

    # ---- ollama
    async def _ollama(self, job: Job):
        try:
            await self._ollama_pull(job, job.ref)
        except ollama.OllamaError as e:
            msg = str(e)
            # A repo that needs signing in answers hf.co with a sign-in address on huggingface.co,
            # and Ollama refuses to follow it to a different host. The long name pulls the same repo.
            if "does not match original host" in msg and job.ref.startswith("hf.co/"):
                try:
                    await self._ollama_pull(job, "huggingface.co/" + job.ref[len("hf.co/"):])
                    return
                except ollama.OllamaError as e2:
                    msg = str(e2)
            raise RuntimeError(explain_pull_error(job.ref, msg)) from None

    async def _ollama_pull(self, job: Job, name: str):
        layers: dict[str, tuple[int, int]] = {}
        sp = _Speed()
        async for ev in ollama.pull(name):
            st = ev.get("status", "")
            job.detail = st
            if ev.get("digest") and ev.get("total"):
                layers[ev["digest"]] = (ev.get("completed", 0) or 0, ev["total"])
                job.done = sum(c for c, _ in layers.values())
                job.total = sum(t for _, t in layers.values())
                job.speed = sp.add(job.done)
                job.eta = (job.total - job.done) / job.speed if job.speed > 0 else None
            self.emit(job)
            if st == "success":
                break

    # ---- files
    async def _files(self, job: Job):
        headers = {"User-Agent": "Prism/1.0"}
        tok = config.get("hf_token")
        sp = _Speed()
        async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=15), follow_redirects=True) as client:
            # sizes first so the progress bar is honest from the start
            for f in job.files:
                h = dict(headers)
                if tok and "huggingface.co" in f.url:
                    h["Authorization"] = f"Bearer {tok}"
                if not f.size:
                    try:
                        r = await client.head(f.url, headers=h)
                        f.size = int(r.headers.get("x-linked-size") or r.headers.get("content-length") or 0)
                    except Exception:
                        pass
            job.total = sum(f.size for f in job.files)
            self.emit(job, True)

            def tick():
                job.done = sum(f.done for f in job.files)
                job.speed = sp.add(job.done)
                job.eta = (job.total - job.done) / job.speed if job.speed > 0 and job.total else None
                self.emit(job)

            for f in job.files:
                dest = Path(f.dest)
                if dest.exists() and (not f.size or dest.stat().st_size == f.size):
                    f.done = f.size or dest.stat().st_size
                    f.status = "done"
                    tick()
                    continue
                f.status = "running"
                job.detail = f.name
                h = dict(headers)
                if tok and "huggingface.co" in f.url:
                    h["Authorization"] = f"Bearer {tok}"
                await fetch(client, f.url, dest, h, f, tick, int(config.get("download_connections") or 8))
                f.status = "done"
                f.done = f.size or dest.stat().st_size
                tick()


STEAL_MIN = 16 * MB   # don't split a piece into halves smaller than this
SLOW_AFTER = 6.0      # seconds between looks at a connection's speed
SLOW_SHARE = 0.35     # slower than this share of the typical connection: open it again


async def fetch(client: httpx.AsyncClient, url: str, dest: Path, headers: dict, item: FileItem, tick, connections: int = 8):
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    meta_p = dest.with_name(dest.name + ".part.json")
    size = item.size
    accept_ranges = True
    if not size:
        r = await client.head(url, headers=headers)
        size = int(r.headers.get("content-length") or 0)
        accept_ranges = r.headers.get("accept-ranges", "bytes") == "bytes"
        item.size = size

    if size and accept_ranges and size > 64 * MB and connections > 1:
        n = max(1, min(connections, size // (32 * MB)))
        segs = None
        if meta_p.exists() and part.exists():
            try:
                m = json.loads(meta_p.read_text(encoding="utf-8"))
                if m.get("size") == size and m.get("url") == url:
                    segs = m["segments"]
            except Exception:
                segs = None
        if segs is None:
            step = size // n
            segs = [[i * step, (size - 1) if i == n - 1 else (i + 1) * step - 1, 0] for i in range(n)]
            with open(part, "wb") as fh:
                fh.truncate(size)
        item.done = sum(s[2] for s in segs)
        last_save = [time.time()]

        def save_meta(force=False):
            if force or time.time() - last_save[0] > 2:
                meta_p.write_text(json.dumps({"url": url, "size": size, "segments": segs}), encoding="utf-8")
                last_save[0] = time.time()

        # Connections to a CDN differ a lot in speed. With one fixed piece each, the fast ones finish and the file
        # ends at the pace of the slowest, so a connection with nothing left takes half of the largest piece still
        # going, and one far slower than the others is dropped and opened again (usually on another server).
        waiting = [s for s in segs if s[0] + s[2] <= s[1]]
        active: list = []
        rates: dict[int, float] = {}

        def left(seg) -> int:
            return seg[1] - (seg[0] + seg[2]) + 1

        def next_piece():
            if waiting:
                return waiting.pop(0)
            big = max(active, key=left, default=None)
            if big is None or left(big) < 2 * STEAL_MIN:
                return None
            mid = big[0] + big[2] + left(big) // 2
            seg = [mid, big[1], 0]
            big[1] = mid - 1  # its connection stops there: it checks the end after every chunk
            segs.append(seg)
            return seg

        def lagging(me: int) -> bool:
            others = sorted(v for k, v in rates.items() if k != me)
            return bool(others) and rates[me] < SLOW_SHARE * others[len(others) // 2]

        async def pull(me: int, seg):
            attempts = 0
            while left(seg) > 0:
                start = seg[0] + seg[2]
                h = dict(headers)
                h["Range"] = f"bytes={start}-{seg[1]}"
                try:
                    async with client.stream("GET", url, headers=h) as r:
                        if r.status_code not in (200, 206):
                            raise httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)
                        if r.status_code == 200 and start != 0:
                            raise RuntimeError("server ignored range request")
                        t0, got = time.monotonic(), 0
                        with open(part, "r+b") as fh:
                            fh.seek(start)
                            async for chunk in r.aiter_bytes(1 * MB):
                                chunk = chunk[:max(0, left(seg))]
                                fh.write(chunk)
                                seg[2] += len(chunk)
                                got += len(chunk)
                                item.done = sum(x[2] for x in segs)
                                tick()
                                save_meta()
                                if left(seg) <= 0:
                                    break
                                dt = time.monotonic() - t0
                                if dt >= SLOW_AFTER:
                                    rates[me] = got / dt
                                    if left(seg) > STEAL_MIN // 2 and lagging(me):
                                        rates.pop(me)
                                        break
                                    t0, got = time.monotonic(), 0
                    attempts = 0
                except (httpx.HTTPError, OSError) as e:
                    attempts += 1
                    if attempts > 6:
                        raise RuntimeError(f"download failed: {e}") from e
                    await asyncio.sleep(min(2 ** attempts, 20))

        async def worker(me: int):
            while (seg := next_piece()) is not None:
                active.append(seg)
                try:
                    await pull(me, seg)
                finally:
                    active.remove(seg)
            rates.pop(me, None)

        tasks = [asyncio.ensure_future(worker(i)) for i in range(n)]
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            save_meta(force=True)
        if sum(x[2] for x in segs) != size:
            raise RuntimeError("download ended early; start it again to resume")
        meta_p.unlink(missing_ok=True)
        part.replace(dest)
        return

    # single stream with resume
    have = part.stat().st_size if part.exists() else 0
    attempts = 0
    while True:
        h = dict(headers)
        if have and accept_ranges:
            h["Range"] = f"bytes={have}-"
        try:
            async with client.stream("GET", url, headers=h) as r:
                if r.status_code == 416:
                    break
                r.raise_for_status()
                mode = "ab" if r.status_code == 206 else "wb"
                if mode == "wb":
                    have = 0
                if not item.size:
                    item.size = int(r.headers.get("content-length") or 0) + have
                with open(part, mode) as fh:
                    async for chunk in r.aiter_bytes(1 * MB):
                        fh.write(chunk)
                        have += len(chunk)
                        item.done = have
                        tick()
            break
        except (httpx.HTTPError, OSError) as e:
            attempts += 1
            if attempts > 6:
                raise RuntimeError(f"download failed: {e}") from e
            await asyncio.sleep(min(2 ** attempts, 20))
            have = part.stat().st_size if part.exists() else 0
    part.replace(dest)


manager: Manager | None = None


def get_manager() -> Manager:
    global manager
    if manager is None:
        manager = Manager()
    return manager
