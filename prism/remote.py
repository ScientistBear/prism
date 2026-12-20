"""Remote access over Tailscale.

Prism only ever listens on 127.0.0.1. To use it from a phone, Tailscale's `serve` publishes it on
this machine's tailnet name with HTTPS (https://<machine>.<tailnet>.ts.net:<port>): only devices
signed in to the user's tailnet can connect, and Tailscale tells Prism who each request is from.

This module reads Tailscale's state, turns that address on and off, and checks every request:

- the Host header must be this machine (loopback or its tailnet name), which stops DNS rebinding;
- a request that came through Tailscale must be from the account that owns this machine, so
  shared-in users and tagged devices are turned away;
- a request that changes something must not come from another site (CSRF), since a page open on
  the phone could otherwise drive Prism's shell and file tools.
"""

from __future__ import annotations

import json
import logging
import os
import time
from urllib.parse import urlsplit

from . import config, procs, system

log = logging.getLogger("prism.remote")

# Tailscale Funnel can publish these ports to the whole internet. Prism never uses them, so it
# can't end up public by accident.
FUNNEL_PORTS = {443, 8443, 10000}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}

_cache: dict = {"at": 0.0, "status": None}


class RemoteError(Exception):
    pass


def local_port() -> int:
    return int(os.environ.get("PRISM_PORT", "8420"))


def bound_to_loopback() -> bool:
    return os.environ.get("PRISM_HOST", "127.0.0.1") in LOOPBACK


def remote_port() -> int:
    try:
        port = int(config.get("remote_port") or local_port())
    except (TypeError, ValueError):
        port = local_port()
    return port


def _json_from(out: str) -> dict:
    i = out.find("{")
    if i < 0:
        raise ValueError(out.strip() or "no output")
    return json.loads(out[i:])


async def _serve_config() -> dict:
    code, out = await procs.host_run([system.tailscale(), "serve", "status", "--json"], timeout=8)
    if code != 0:
        return {}
    try:
        return _json_from(out)
    except ValueError:
        return {}  # "No serve config" is printed as plain text


async def status(refresh: bool = False) -> dict:
    """What Tailscale says about this machine, and whether Prism is on the tailnet."""
    if not refresh and _cache["status"] and time.time() - _cache["at"] < 30:
        return _cache["status"]
    st: dict = {"installed": True, "running": False, "enabled": False, "port": remote_port()}
    code, out = await procs.host_run([system.tailscale(), "status", "--json"], timeout=8)
    try:
        d = _json_from(out)
    except ValueError:
        st["installed"] = "not found" not in out and "No such file" not in out
        st["error"] = out.strip()[:300]
        d = None
    if d:
        me = d.get("Self") or {}
        users = d.get("User") or {}
        owner = (users.get(str(me.get("UserID"))) or {}).get("LoginName", "")
        st.update(
            running=d.get("BackendState") == "Running",
            state=d.get("BackendState"),
            dns=(me.get("DNSName") or "").rstrip("."),
            ips=me.get("TailscaleIPs") or [],
            device=me.get("HostName", ""),
            owner=owner,
            https=bool(d.get("CertDomains")),
        )
        if st["running"] and st["dns"]:
            web = (await _serve_config()).get("Web") or {}
            mine = f"http://127.0.0.1:{local_port()}"
            handlers = (web.get(f"{st['dns']}:{st['port']}") or {}).get("Handlers") or {}
            target = (handlers.get("/") or {}).get("Proxy", "")
            st["enabled"] = target.rstrip("/") in (mine, f"http://localhost:{local_port()}")
            st["conflict"] = bool(handlers) and not st["enabled"]
            st["url"] = f"https://{st['dns']}:{st['port']}"
    _cache.update(at=time.time(), status=st)
    return st


async def enable() -> dict:
    st = await status(refresh=True)
    port = st["port"]
    if not st["installed"]:
        raise RemoteError("Tailscale isn't installed on this computer.")
    if not st["running"]:
        raise RemoteError("Tailscale isn't connected. Sign in to Tailscale on this computer first.")
    if not st.get("https"):
        raise RemoteError("HTTPS certificates are off for your tailnet. Turn them on in the Tailscale admin console under DNS, then try again.")
    if port in FUNNEL_PORTS:
        raise RemoteError(f"Port {port} can be made public with Tailscale Funnel, so Prism won't use it. Pick another port.")
    if st.get("conflict"):
        raise RemoteError(f"Port {port} on your tailnet is already used by something else. Pick another port.")
    code, out = await procs.host_run(
        [system.tailscale(), "serve", "--bg", f"--https={port}", f"http://127.0.0.1:{local_port()}"], timeout=40)
    if code != 0:
        raise RemoteError(out.strip()[-400:] or "tailscale serve failed")
    log.info("remote access on at https://%s:%s", st["dns"], port)
    return await status(refresh=True)


async def disable() -> dict:
    st = await status(refresh=True)
    if st.get("enabled"):
        code, out = await procs.host_run([system.tailscale(), "serve", f"--https={st['port']}", "off"], timeout=20)
        if code != 0:
            raise RemoteError(out.strip()[-400:] or "tailscale serve off failed")
        log.info("remote access off")
    return await status(refresh=True)


# ---------------------------------------------------------------- request checks

def _host_of(value: str) -> str:
    value = (value or "").strip().lower()
    if value.startswith("["):  # [::1]:8420
        return value[1:value.find("]")] if "]" in value else value
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def is_remote(headers) -> bool:
    """Did this request come in through Tailscale rather than from this computer's browser?"""
    return "tailscale-user-login" in headers or "x-forwarded-for" in headers


async def check(method: str, headers) -> str | None:
    """Why this request must be refused, or None to let it through."""
    host = _host_of(headers.get("host", ""))
    remote = is_remote(headers)
    st = _cache["status"]
    if remote or (host not in LOOPBACK and bound_to_loopback()):
        st = await status()
    if bound_to_loopback():
        allowed = set(LOOPBACK)
        if st and st.get("dns"):
            allowed.add(st["dns"].lower())
            allowed.update(ip.lower() for ip in st.get("ips") or [])
        if host not in allowed:
            return "Unknown host name"
    if remote:
        login = headers.get("tailscale-user-login", "")
        owner = (st or {}).get("owner", "")
        if not login:
            return "Prism only answers people signed in to this tailnet"
        if not owner or login.lower() != owner.lower():
            return "This Prism belongs to another Tailscale account"
    if method in UNSAFE:
        if headers.get("sec-fetch-site") == "cross-site":
            return "Requests from other sites aren't allowed"
        origin = headers.get("origin")
        if origin:
            o = urlsplit(origin)
            if origin == "null" or (o.netloc or "").lower() != (headers.get("host") or "").lower():
                return "Requests from other sites aren't allowed"
    return None
