"""Lending this GPU (share.py) and borrowing another computer's (borrow.py)."""
import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from prism import borrow, config, remote, share
from prism.catalog import catalog

KEY = "k" * 24
OWNER = "me@example.com"
TS = "box.tail1234.ts.net"


@pytest.fixture(autouse=True)
def lending(monkeypatch):
    monkeypatch.setenv("PRISM_HOST", "127.0.0.1")
    monkeypatch.setenv("PRISM_PORT", "8420")
    remote._cache.update(at=time.time(), status={"installed": True, "running": True, "dns": TS, "ips": ["100.64.0.5"],
                                                 "owner": OWNER, "https": True})
    share._devices.update(at=time.time(), by_ip={"100.64.0.9": "laptop"})
    old = {k: config.get(k) for k in ("share_on", "share_key", "share_chat", "share_media")}
    config.save({"share_on": True, "share_key": KEY, "share_chat": True, "share_media": True})
    share.borrowers.clear()
    yield
    config.save(old)
    remote._cache.update(at=0.0, status=None)


def admit(method, path, **h):
    return asyncio.run(share.admit(method, path, {k.replace("_", "-"): v for k, v in h.items()}))


def test_only_the_shared_routes_get_through():
    assert admit("GET", f"/api/share/{KEY}/api/media/catalog")[0] == "/api/media/catalog"
    assert admit("POST", f"/api/share/{KEY}/api/generate")[0] == "/api/generate"
    assert admit("GET", f"/api/share/{KEY}/api/generate/jobs/0123abcd")[0] == "/api/generate/jobs/0123abcd"
    assert admit("DELETE", f"/api/share/{KEY}/api/gallery/g_0123abcd")[0] == "/api/gallery/g_0123abcd"
    assert admit("POST", f"/api/share/{KEY}/ollama/api/chat")[0] == "/ollama/api/chat"
    for method, path in [("GET", "/api/settings"), ("PUT", "/api/settings"), ("POST", "/api/shutdown"), ("GET", "/api/chats"),
                         ("GET", "/api/fs/browse"), ("POST", "/api/update/apply"), ("DELETE", "/api/gallery/../settings"),
                         ("GET", "/api/gallery"), ("POST", "/api/share"), ("POST", "/api/chats/x/send"), ("GET", "/api/share")]:
        rest, why, _ = admit(method, f"/api/share/{KEY}{path}")
        assert rest is None and why == "Not shared", (method, path)


def test_the_key_and_the_switch_are_checked():
    assert admit("GET", f"/api/share/{'x' * 24}/api/status")[1].startswith("Wrong pairing key")
    assert admit("GET", "/api/share/short/api/status")[1] == "Not found"
    config.save({"share_on": False})
    assert "isn't lending" in admit("GET", f"/api/share/{KEY}/api/status")[1]


def test_chat_and_media_can_be_lent_separately():
    config.save({"share_chat": False})
    assert admit("POST", f"/api/share/{KEY}/ollama/api/chat")[1] == "Not shared"
    assert admit("POST", f"/api/share/{KEY}/api/generate")[0] == "/api/generate"
    config.save({"share_chat": True, "share_media": False})
    assert admit("POST", f"/api/share/{KEY}/api/generate")[1] == "Not shared"
    assert admit("GET", f"/api/share/{KEY}/api/status")[0] == "/api/status"


def test_borrowers_are_named_by_their_tailscale_device():
    rest, _, who = admit("POST", f"/api/share/{KEY}/api/generate", x_forwarded_for="100.64.0.9", x_prism_borrower="spoofed")
    assert who == "laptop"
    admit("POST", f"/api/share/{KEY}/ollama/api/chat", x_forwarded_for="100.64.0.9")
    b = share.status()["borrowers"][0]
    assert b["name"] == "laptop" and b["jobs"] == 1 and b["chats"] == 1


def test_a_computer_name_in_any_language(monkeypatch):
    # Windows lets a computer be called anything; HTTP headers only carry ASCII
    monkeypatch.setattr(borrow.socket, "gethostname", lambda: "ノード")
    monkeypatch.setattr(borrow, "base", lambda: f"https://{TS}:8420/api/share/{KEY}")
    monkeypatch.setattr(config, "get", lambda k, d=None, _get=config.get: "" if k == "borrow_name" else _get(k, d))

    async def ask():
        async with borrow.client() as c:
            return c.build_request("GET", "/api/share/hello").headers["x-prism-borrower"]
    sent = asyncio.run(ask())
    assert sent.isascii() and borrow.me() == "ノード"
    rest, _, who = admit("POST", f"/api/share/{KEY}/api/generate", x_forwarded_for="100.64.0.30", x_prism_borrower=sent)
    assert rest == "/api/generate" and who == "ノード"


def test_through_the_server():
    from prism.server import app
    c = TestClient(app, base_url="http://127.0.0.1:8420")
    assert c.get(f"/api/share/{KEY}/api/status").status_code == 200
    assert c.get(f"/api/share/{KEY}/api/settings").status_code == 403
    assert c.post(f"/api/share/{KEY}/api/shutdown").status_code == 403
    assert c.get(f"/api/share/{'x' * 24}/api/status").status_code == 403
    assert c.get("/api/share/hello").json()["sharing"] is True
    # another tailnet account is turned away before the key is even looked at
    r = c.get(f"/api/share/{KEY}/api/status", headers={"host": f"{TS}:8420", "tailscale-user-login": "someone@else.com",
                                                        "x-forwarded-for": "100.64.0.20"})
    assert r.status_code == 403 and "another Tailscale account" in r.json()["detail"]
    # and an upload can be removed again, but nothing outside the uploads
    att = c.post(f"/api/share/{KEY}/api/uploads", files={"files": ("a.txt", b"hi", "text/plain")}).json()["files"][0]["id"]
    assert c.delete(f"/api/share/{KEY}/api/uploads/{att}").json() == {"ok": True}
    assert c.delete(f"/api/share/{KEY}/api/uploads/..%2Fsettings").status_code in (400, 403, 404)


@pytest.mark.parametrize("code,url,key", [
    ("https://box.tail1234.ts.net:8420#" + KEY, "https://box.tail1234.ts.net:8420", KEY),
    ("box.tail1234.ts.net:8420#" + KEY, "https://box.tail1234.ts.net:8420", KEY),
    (f"https://box.tail1234.ts.net:8420/api/share/{KEY}/api/status", "https://box.tail1234.ts.net:8420", KEY),
    ("  https://box.tail1234.ts.net:8420/  ", "https://box.tail1234.ts.net:8420", ""),
])
def test_connection_codes(code, url, key):
    assert borrow.parse_code(code) == (url, key)


def test_bad_connection_code():
    with pytest.raises(borrow.BorrowError):
        borrow.parse_code("ftp://")


def test_borrowing_routes_chat_and_models(monkeypatch):
    old = {k: config.get(k) for k in ("borrow_on", "borrow_url", "borrow_key", "borrow_chat", "borrow_media")}
    try:
        config.save({"borrow_on": True, "borrow_url": "https://big.tail1234.ts.net:8420", "borrow_key": KEY,
                     "borrow_chat": True, "borrow_media": True})
        borrow.CACHE["catalog"] = [{"id": "img_x", "title": "X", "kind": "image", "supported": True, "ready": True, "files": []}]
        borrow.route()
        assert config.get("ollama_url") == f"https://big.tail1234.ts.net:8420/api/share/{KEY}/ollama"
        assert list(catalog.entries) == ["img_x"] and catalog.status(catalog.entries["img_x"], {})["ready"]
        from prism import cloud
        assert not cloud.wanted("media")  # borrowing beats the cloud GPU
        config.save({"borrow_chat": False})
        borrow.route()
        assert "/api/share/" not in config.get("ollama_url")
        borrow.disconnect()
        assert catalog.remote is None and "/api/share/" not in config.get("ollama_url")
    finally:
        config.save(old)
        borrow.CACHE["catalog"] = None
        borrow.route()
