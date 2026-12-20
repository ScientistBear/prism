"""Lend this computer's GPU to your other computers over Tailscale.

The computer that borrows keeps its own chats, gallery and project files; this one runs the heavy work:
its chat models (Ollama) and its picture, video, 3D, speech and sound jobs. Results go back to the
borrower, which keeps them and removes them here.

Everything a borrower uses is under one address with a pairing key in it:

    https://<this machine>.<tailnet>.ts.net:<port>/api/share/<key>/...

Remote access (remote.py) carries it, so the same checks apply first: only devices signed in to the
Tailscale account that owns this computer get through. Then the key must match, sharing must be on,
and the path must be on the short list below: jobs, uploads, results, models, speech, and Ollama.
Settings, chats, files, the shell tools and Quit are never reachable this way.
"""

from __future__ import annotations

import hmac
import json
import logging
import re
import secrets
import socket
import time
from urllib.parse import unquote

from . import config

log = logging.getLogger("prism.share")

# (method, path) a borrower may use, after /api/share/<key>
ALLOWED = [
    ("GET", r"/api/share/hello"),
    ("GET", r"/api/status"),
    ("GET", r"/api/system"),
    ("GET", r"/api/media/catalog"),
    ("GET", r"/api/media/thumb/[^/]+"),
    ("POST", r"/api/media/download"),
    ("GET", r"/api/downloads"),
    ("POST", r"/api/uploads"),
    ("POST", r"/api/generate"),
    ("GET", r"/api/generate/jobs"),
    ("GET", r"/api/generate/jobs/[0-9a-f]+"),
    ("POST", r"/api/generate/[0-9a-f]+/cancel"),
    ("DELETE", r"/api/uploads/att_[0-9a-f]+"),
    ("GET", r"/media/gallery/[^/]+"),
    ("DELETE", r"/api/gallery/g_[0-9a-f]+"),
    ("GET", r"/api/tts"),
    ("POST", r"/api/tts/speak"),
    ("POST", r"/api/tts/say"),
    ("POST", r"/api/tts/voices"),
    ("DELETE", r"/api/tts/voices/[^/]+"),
    ("GET", r"/media/uploads/[^/]+"),
    ("POST", r"/api/vram/free"),
]
_allowed = [(m, re.compile(p + r"$")) for m, p in ALLOWED]
PREFIX = re.compile(r"^/api/share/([A-Za-z0-9_-]{16,})(/.*)$")

borrowers: dict[str, dict] = {}  # name -> {"login", "last", "requests", "jobs"}


def key() -> str:
    return config.get("share_key") or ""


def on() -> bool:
    return bool(config.get("share_on") and key())


def new_key() -> str:
    k = secrets.token_urlsafe(18)
    config.save({"share_key": k})
    return k


def allowed(method: str, path: str) -> bool:
    if path.startswith("/ollama/") or path == "/ollama":
        return bool(config.get("share_chat"))
    if not config.get("share_media") and path not in ("/api/share/hello", "/api/status", "/api/system"):
        return False
    return any(m == method and rx.match(path) for m, rx in _allowed)


async def admit(method: str, path: str, headers) -> tuple[str | None, str | None, str]:
    """For /api/share/<key>/<rest>: (rest, None, who) to let it through as <rest>, or (None, why, "") to refuse."""
    m = PREFIX.match(path)
    if not m:
        return None, "Not found", ""
    given, rest = m.group(1), m.group(2)
    if not on():
        return None, "This computer isn't lending its GPU right now", ""
    if not hmac.compare_digest(given, key()):
        return None, "Wrong pairing key: copy the connection code again", ""
    if not allowed(method, rest):
        return None, "Not shared", ""
    # Tailscale tells us which device it is (its address); Ollama's requests don't carry Prism's header
    ip = (headers.get("x-forwarded-for") or "").split(",")[0].strip()
    name = await _device(ip) or unquote(headers.get("x-prism-borrower") or "").strip()[:64] or ip or "another computer"
    b = borrowers.setdefault(name, {"login": headers.get("tailscale-user-login", ""), "requests": 0, "jobs": 0, "chats": 0, "first": time.time()})
    b["last"] = time.time()
    b["requests"] += 1
    if method == "POST" and rest in ("/api/generate", "/api/tts/speak", "/api/tts/say"):
        b["jobs"] += 1
    if method == "POST" and rest in ("/ollama/api/chat", "/ollama/api/generate"):
        b["chats"] += 1
    return rest, None, name


_devices: dict = {"at": 0.0, "by_ip": {}}


async def _device(ip: str) -> str:
    """The Tailscale device name for a tailnet address (looked up at most once a minute)."""
    if not ip:
        return ""
    if ip not in _devices["by_ip"] and time.time() - _devices["at"] > 60:
        _devices["at"] = time.time()
        from . import procs, system
        try:
            code, out = await procs.host_run([system.tailscale(), "status", "--json"], timeout=8)
            st = json.loads(out[out.find("{"):]) if code == 0 else {}
            for p in [st.get("Self") or {}, *(st.get("Peer") or {}).values()]:
                for a in p.get("TailscaleIPs") or []:
                    _devices["by_ip"][a] = p.get("HostName") or (p.get("DNSName") or "").split(".")[0]
        except Exception:  # noqa: BLE001
            pass
    return _devices["by_ip"].get(ip, "")


def hello() -> dict:
    """What a borrower sees before pairing (only devices on your own Tailscale account can ask)."""
    from . import updater
    return {"prism": True, "name": socket.gethostname(), "sharing": on(), "version": updater.VERSION.get("commit", ""),
            "chat": bool(config.get("share_chat")), "media": bool(config.get("share_media"))}


def status() -> dict:
    now = time.time()
    return {"on": on(), "key": key() if on() else "", "chat": bool(config.get("share_chat")), "media": bool(config.get("share_media")),
            "name": socket.gethostname(),
            "borrowers": sorted(({"name": n, **b, "ago": round(now - b["last"])} for n, b in borrowers.items()), key=lambda b: b["ago"])}
