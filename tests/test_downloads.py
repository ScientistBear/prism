"""The resumable multi-connection downloader, against a local HTTP server that honours Range."""
import asyncio
import os
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from prism import downloads


class RangeHandler(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_head(self):
        path = self.translate_path(self.path)
        if not os.path.isfile(path):
            return super().send_head()
        size = os.path.getsize(path)
        rng = self.headers.get("Range")
        f = open(path, "rb")
        if rng and rng.startswith("bytes="):
            a, b = rng[6:].split("-")
            a = int(a)
            b = int(b) if b else size - 1
            f.seek(a)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
            self.send_header("Content-Length", str(b - a + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self._remaining = b - a + 1
            return f
        self.send_response(200)
        self.send_header("Content-Length", str(size))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self._remaining = size
        return f

    slow: dict = {}  # {"first": seconds to sleep per 64 KB on the first ranged request}

    def copyfile(self, src, dst):
        left = getattr(self, "_remaining", None)
        nap = RangeHandler.slow.pop("first", 0) if self.headers.get("Range") else 0
        while left is None or left > 0:
            if nap:
                time.sleep(nap)
            chunk = src.read(min(65536, left) if left is not None else 65536)
            if not chunk:
                break
            dst.write(chunk)
            if left is not None:
                left -= len(chunk)


@pytest.fixture()
def server(tmp_path):
    root = tmp_path / "srv"
    root.mkdir()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(RangeHandler, directory=str(root)))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield root, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.mark.parametrize("segmented", [True, False])
def test_fetch_matches_source(server, tmp_path, monkeypatch, segmented):
    root, base = server
    data = os.urandom(3 * 1024 * 1024 + 123)
    (root / "model.bin").write_bytes(data)
    if segmented:
        monkeypatch.setattr(downloads, "MB", 16 * 1024)  # makes the 64 MB threshold 1 MB
    dest = tmp_path / "out" / "model.bin"
    item = downloads.FileItem(url=f"{base}/model.bin", dest=str(dest), name="model.bin")

    async def run():
        async with httpx.AsyncClient() as c:
            await downloads.fetch(c, item.url, dest, {}, item, lambda: None, connections=4)

    asyncio.run(run())
    assert dest.read_bytes() == data
    assert not dest.with_name("model.bin.part").exists()
    assert item.done == len(data)


def test_resume_from_partial(server, tmp_path):
    root, base = server
    data = os.urandom(512 * 1024)
    (root / "f.bin").write_bytes(data)
    dest = tmp_path / "f.bin"
    dest.with_name("f.bin.part").write_bytes(data[:200_000])  # an interrupted earlier download
    item = downloads.FileItem(url=f"{base}/f.bin", dest=str(dest), name="f.bin")

    async def run():
        async with httpx.AsyncClient() as c:
            await downloads.fetch(c, item.url, dest, {}, item, lambda: None, connections=1)

    asyncio.run(run())
    assert dest.read_bytes() == data


@pytest.mark.parametrize("rescue", ["steal", "reopen"])
def test_one_slow_connection_does_not_hold_up_the_file(server, tmp_path, monkeypatch, rescue):
    root, base = server
    data = os.urandom(96 * 1024 * 1024)
    (root / "big.bin").write_bytes(data)
    monkeypatch.setattr(downloads, "STEAL_MIN", (256 * 1024) if rescue == "steal" else 4 * 1024 * 1024)
    monkeypatch.setattr(downloads, "SLOW_AFTER", 999 if rescue == "steal" else 0.3)
    RangeHandler.slow["first"] = 0.05  # 1.3 MB/s: its 32 MB share alone would take 25 s
    dest = tmp_path / "out" / "big.bin"
    item = downloads.FileItem(name="big.bin", url=f"{base}/big.bin", dest=str(dest), size=len(data))

    async def go():
        async with httpx.AsyncClient(timeout=30) as c:
            await downloads.fetch(c, item.url, dest, {}, item, lambda: None, 3)
    t0 = time.time()
    asyncio.run(go())
    assert time.time() - t0 < 12
    assert dest.read_bytes() == data and item.done == len(data)
    assert not list(dest.parent.glob("*.part*"))
