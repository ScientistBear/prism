"""Smoke test for a running Prism: the main endpoints answer, a chat can be made and deleted, and
Quit stops it. CI runs it on Linux and Windows after starting Prism the way a user would.

    python tests/smoke.py http://127.0.0.1:8420
"""

from __future__ import annotations

import sys
import time

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8420").rstrip("/")
H = {"Origin": BASE}
failures = []


def check(name, fn):
    try:
        detail = fn()
        print(f"ok    {name}{f': {detail}' if detail else ''}", flush=True)
    except Exception as e:  # noqa: BLE001
        failures.append(name)
        print(f"FAIL  {name}: {type(e).__name__}: {e}", flush=True)


def get(path):
    r = httpx.get(BASE + path, timeout=30)
    r.raise_for_status()
    return r.json()


def main():
    for _ in range(120):
        try:
            httpx.get(BASE + "/api/ping", timeout=5).raise_for_status()
            break
        except httpx.HTTPError:
            time.sleep(0.5)
    else:
        print("Prism never answered")
        sys.exit(1)

    check("page", lambda: f"{len(httpx.get(BASE + '/', timeout=10).text)} bytes" if "Prism" in httpx.get(BASE + "/", timeout=10).text else 1 / 0)
    check("status", lambda: f"version {get('/api/status').get('version') or '?'}")
    check("system", lambda: f"RAM {get('/api/system')['ram'].get('total', 0) / 2**30:.1f} GB, GPU {get('/api/system')['gpu'].get('available')}")
    check("hardware scan", lambda: str(get("/api/system/scan").get("tier", "")))
    check("settings", lambda: f"{len(get('/api/settings'))} keys")
    check("media catalog", lambda: f"{len(get('/api/media/catalog')['templates'])} models")
    check("updates", lambda: get("/api/update").get("unavailable") or f"{get('/api/update')['version']}")
    check("speech", lambda: f"installed {get('/api/tts').get('installed')}")
    check("gallery", lambda: f"{len(get('/api/gallery')['items'])} items")

    def chat_roundtrip():
        c = httpx.post(BASE + "/api/chats", json={"title": "smoke test", "temporary": True}, headers=H, timeout=10)
        c.raise_for_status()
        cid = c.json()["id"]
        d = httpx.delete(BASE + f"/api/chats/{cid}", headers=H, timeout=10)
        d.raise_for_status()
        return cid
    check("make and delete a chat", chat_roundtrip)

    def upload():
        r = httpx.post(BASE + "/api/uploads", files={"files": ("dot.png", _png(), "image/png")}, headers=H, timeout=10)
        r.raise_for_status()
        return str(r.json())[:80]
    check("upload", upload)

    check("folder browser", lambda: f"{len(get('/api/fs/browse').get('dirs', []))} folders")

    def quit_prism():
        httpx.post(BASE + "/api/shutdown", headers=H, timeout=10).raise_for_status()
        for _ in range(60):
            try:
                httpx.get(BASE + "/api/status", timeout=1)
                time.sleep(0.5)
            except httpx.HTTPError:
                return "stopped"
        raise RuntimeError("still running 30 s after Quit")
    check("quit", quit_prism)

    print(f"\n{'all passed' if not failures else 'FAILED: ' + ', '.join(failures)}")
    sys.exit(1 if failures else 0)


def _png() -> bytes:
    import base64
    return base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg==")


if __name__ == "__main__":
    main()
