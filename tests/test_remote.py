"""The request guard that keeps Prism private when it's reachable over Tailscale."""
import asyncio
import time

import pytest

from prism import remote

OWNER = "me@example.com"
TS = "box.tail1234.ts.net"


@pytest.fixture(autouse=True)
def tailscale_state(monkeypatch):
    monkeypatch.setenv("PRISM_HOST", "127.0.0.1")
    monkeypatch.setenv("PRISM_PORT", "8420")
    remote._cache.update(at=time.time(), status={
        "installed": True, "running": True, "dns": TS, "ips": ["100.64.0.5"], "owner": OWNER, "https": True,
    })
    yield
    remote._cache.update(at=0.0, status=None)


def check(method="GET", **headers):
    return asyncio.run(remote.check(method, {k.replace("_", "-"): v for k, v in headers.items()}))


def test_local_browser_is_allowed():
    assert check(host="127.0.0.1:8420") is None
    assert check(host="localhost:8420") is None
    assert check("POST", host="127.0.0.1:8420", origin="http://127.0.0.1:8420") is None


def test_other_host_names_are_refused():
    # a hostile page that points its own domain at 127.0.0.1 (DNS rebinding)
    assert check(host="evil.example:8420") == "Unknown host name"


def test_owner_over_tailscale_is_allowed():
    h = {"host": f"{TS}:8420", "tailscale_user_login": OWNER, "x_forwarded_for": "100.64.0.9"}
    assert check(**h) is None
    assert check("POST", origin=f"https://{TS}:8420", **h) is None


def test_other_tailnet_users_and_tagged_devices_are_refused():
    assert check(host=f"{TS}:8420", tailscale_user_login="friend@example.com") is not None
    assert check(host=f"{TS}:8420", x_forwarded_for="100.64.0.9") is not None  # tagged device: no login


def test_cross_site_writes_are_refused():
    ts = {"host": f"{TS}:8420", "tailscale_user_login": OWNER}
    assert check("POST", origin="https://evil.example", **ts) is not None
    assert check("POST", host="127.0.0.1:8420", origin="null") is not None
    assert check("DELETE", host="127.0.0.1:8420", sec_fetch_site="cross-site") is not None
    # reading is fine: the browser won't hand another site the response anyway
    assert check("GET", origin="https://evil.example", **ts) is None


def test_funnel_ports_are_never_used(monkeypatch):
    async def fake_status(refresh=False):
        return {**remote._cache["status"], "port": 443, "enabled": False, "conflict": False}
    monkeypatch.setattr(remote, "status", fake_status)
    with pytest.raises(remote.RemoteError, match="Funnel"):
        asyncio.run(remote.enable())
