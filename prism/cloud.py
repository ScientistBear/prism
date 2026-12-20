"""Cloud GPU through RunPod: rent a bigger graphics card by the hour and run Prism's models on it.

One pod ("prism-cloud") runs ComfyUI and Ollama behind a token gate (cloud/gate.py, set up by
cloud/boot.sh). While it's in use, Prism points its ComfyUI and Ollama addresses at the pod (in memory
only), so pictures, video, 3D and chat run there; model files a job needs are downloaded straight to
the pod. The pod stops by itself when it's been idle a while, and at a hard time limit.

You create the RunPod account and API key yourself and paste the key into Settings.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone

import httpx

from . import config

log = logging.getLogger("prism.cloud")
API = "https://api.runpod.io/v2"
POD_NAME = "prism-cloud"
GATE_PORT = 8000
HERE = config.ROOT / "cloud"

_gpus: tuple[float, list] = (0.0, [])
_pod: dict | None = None
_gate: dict | None = None
_last_use = time.time()
_starting: asyncio.Future | None = None
_watch: asyncio.Task | None = None


class CloudError(Exception):
    pass


def key() -> str:
    return (config.get("runpod_api_key") or "").strip()


def wanted(kind: str) -> bool:
    """Does the user want this kind of work ("media" or "chat") on the cloud GPU?"""
    from . import borrow
    if borrow.wanted(kind):  # borrowing one of your own computers' GPU comes first
        return False
    return bool(key() and config.get("cloud_on") and config.get("cloud_media" if kind == "media" else "cloud_chat"))


async def _req(method: str, path: str, **kw) -> dict | list | None:
    if not key():
        raise CloudError("Add your RunPod API key in Settings first.")
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10)) as c:
        r = await c.request(method, API + path, headers={"Authorization": f"Bearer {key()}"}, **kw)
    if r.status_code == 401:
        raise CloudError("RunPod didn't accept the API key. Check it in Settings.")
    if r.status_code == 402:
        raise CloudError("Your RunPod balance is too low. Add credit at runpod.io, then try again.")
    if r.status_code >= 400:
        try:
            msg = r.json().get("message") or r.json().get("error") or r.text
        except Exception:
            msg = r.text
        raise CloudError(f"RunPod: {str(msg)[:300]}")
    return r.json() if r.content else None


async def gpus() -> list[dict]:
    """GPUs you can rent, cheapest first, with their prices and how available they are."""
    global _gpus
    if time.time() - _gpus[0] < 300 and _gpus[1]:
        return _gpus[1]
    d = await _req("GET", "/catalog/gpus", params={"product": "POD", "include": "AVAILABILITY", "minCudaVersion": "12.8"})
    out = []
    for g in (d or {}).get("gpus", []):
        price = g.get("price") or {}
        if not (price.get("secure") or price.get("community")):
            continue
        out.append({"id": g["id"], "name": g.get("name") or g["id"], "memory": g.get("memory"), "availability": g.get("availability") or "NONE",
                    "secure": price.get("secure") if g.get("secure") else None, "community": price.get("community") if g.get("community") else None})
    out.sort(key=lambda g: (g["availability"] == "NONE", min(x for x in (g["secure"], g["community"]) if x) or 99))
    _gpus = (time.time(), out)
    return out


async def balance() -> dict | None:
    try:
        return await _req("GET", "/billing/balance")
    except CloudError:
        return None


async def find_pod() -> dict | None:
    global _pod
    pid = config.get("cloud_pod_id")
    if pid:
        try:
            _pod = await _req("GET", f"/pods/{pid}")
            if _pod and _pod.get("status") != "TERMINATED":
                return _pod
        except CloudError as e:
            if "not found" not in str(e).lower() and "404" not in str(e):
                raise
    pods = await _req("GET", "/pods") or []
    pods = pods.get("pods", pods) if isinstance(pods, dict) else pods
    _pod = next((p for p in pods if p.get("name") == POD_NAME and p.get("status") != "TERMINATED"), None)
    if _pod:
        config.save({"cloud_pod_id": _pod["id"]})
    return _pod


def gate_url(pod: dict | None = None) -> str | None:
    pod = pod or _pod
    tok = config.get("cloud_token")
    if not pod or not tok:
        return None
    return f"https://{pod['id']}-{GATE_PORT}.proxy.runpod.net/t/{tok}"


async def gate_status(pod: dict | None = None) -> dict | None:
    url = gate_url(pod)
    if not url:
        return None
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.get(url + "/prism/status")
        return r.json() if r.status_code == 200 else None
    except Exception:
        return None


def _stop_at() -> str:
    hours = float(config.get("cloud_max_hours") or 6)
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


async def create(gpu: str | None = None, cloud: str | None = None, disk: int | None = None) -> dict:
    """Rent a new pod: the chosen GPU, a disk for the models, and the engine set up on first start."""
    global _pod
    s = config.load()
    gpu = gpu or s.get("cloud_gpu")
    if not gpu:
        raise CloudError("Pick a GPU first.")
    tok = secrets.token_urlsafe(24)
    config.save({"cloud_token": tok, "cloud_gpu": gpu, "cloud_type": cloud or s.get("cloud_type") or "SECURE",
                 "cloud_disk_gb": int(disk or s.get("cloud_disk_gb") or 100)})
    s = config.load()
    body = {
        "name": POD_NAME,
        "image": s.get("cloud_image") or "runpod/pytorch:1.0.2-cu1281-torch280-ubuntu2404",
        "gpu": {"id": gpu, "count": 1, "minCudaVersion": "12.8"},
        "cloud": s["cloud_type"],
        "disk": 30,
        "mounts": {"persistent": {"size": int(s["cloud_disk_gb"]), "path": "/workspace"}},
        "ports": [f"{GATE_PORT}/http"],
        "env": {"PRISM_TOKEN": tok, "PRISM_GATE": base64.b64encode((HERE / "gate.py").read_bytes()).decode(),
                "PRISM_BOOT": base64.b64encode((HERE / "boot.sh").read_bytes()).decode()},
        "entrypoint": ["bash", "-c"],
        "cmd": ['echo "$PRISM_BOOT" | base64 -d > /prism-boot.sh && exec bash /prism-boot.sh'],
        "stopAt": _stop_at(),
        "restarts": {"policy": "ON_FAILURE", "max": 3},
    }
    _pod = await _req("POST", "/pods", json=body)
    config.save({"cloud_pod_id": _pod["id"]})
    log.info("created RunPod pod %s on %s", _pod["id"], gpu)
    touch()
    return _pod


async def start() -> dict:
    global _pod
    pod = await find_pod()
    if not pod:  # renting a new one is your choice, in Settings
        raise CloudError("There's no cloud GPU yet. Start one in Settings → Cloud GPU.")
    if pod["status"] in ("EXITED", "ERROR"):
        _pod = await _req("POST", f"/pods/{pod['id']}/action", json={"action": "start", "stopAt": _stop_at()})
        log.info("started RunPod pod %s", pod["id"])
    touch()
    return _pod or pod


async def stop() -> dict | None:
    global _pod, _gate
    pod = await find_pod()
    unroute()
    if pod and pod["status"] in ("RUNNING", "STARTING", "PROVISIONING"):
        _pod = await _req("POST", f"/pods/{pod['id']}/action", json={"action": "stop"})
        log.info("stopped RunPod pod %s", pod["id"])
    _gate = None
    return _pod


async def delete() -> None:
    """Terminate the pod: its disk (and the models on it) is gone, and so are all its charges."""
    global _pod, _gate
    pod = await find_pod()
    unroute()
    if pod:
        await _req("DELETE", f"/pods/{pod['id']}")
        log.info("deleted RunPod pod %s", pod["id"])
    config.save({"cloud_pod_id": "", "cloud_token": ""})
    _pod = _gate = None


def touch():
    global _last_use
    _last_use = time.time()


def route():
    """Point Prism's engines at the pod (in memory; Settings keeps your local addresses)."""
    url = gate_url()
    if not url:
        return
    from . import comfy as C
    if wanted("media") and config.OVERRIDES.get("comfy_url") != url + "/comfy":
        config.OVERRIDES["comfy_url"] = url + "/comfy"
        C.comfy.invalidate_connection()
    if wanted("chat"):
        config.OVERRIDES["ollama_url"] = url + "/ollama"


def unroute():
    from . import comfy as C
    had = config.OVERRIDES.pop("comfy_url", None)
    config.OVERRIDES.pop("ollama_url", None)
    if had:
        C.comfy.invalidate_connection()


def routed(kind: str) -> bool:
    return ("comfy_url" if kind == "media" else "ollama_url") in config.OVERRIDES


async def ensure(kind: str, on_stage=None) -> bool:
    """Make sure the pod is up and its engines answer, starting it if needed. Up to 20 minutes the
    first time (it installs ComfyUI and Ollama), a minute or two after that."""
    global _starting, _gate
    touch()
    if routed(kind) and _gate and _gate.get("state") == "Ready":
        return True
    if _starting and not _starting.done():
        return await _starting

    async def go():
        global _gate
        pod = await start()
        t0 = time.time()
        while time.time() - t0 < 1500:
            pod = await find_pod()
            if not pod or pod.get("status") in ("TERMINATED",):
                raise CloudError("The cloud GPU went away. Start it again in Settings.")
            if pod.get("status") == "ERROR":
                raise CloudError("The cloud GPU failed to start. See RunPod's console, or delete it and start a new one in Settings.")
            g = await gate_status(pod) if pod.get("status") == "RUNNING" else None
            _gate = g
            stage = g["state"] if g else {"PROVISIONING": "Renting the GPU", "STARTING": "Starting the cloud GPU"}.get(pod.get("status"), "Connecting")
            if on_stage:
                on_stage(f"Cloud GPU · {stage}")
            if g and g.get("state") == "Ready":
                route()
                return True
            if g and str(g.get("state", "")).startswith("Failed"):
                raise CloudError(f"The cloud GPU's setup failed: {g['state']}")
            await asyncio.sleep(5)
        raise CloudError("The cloud GPU took too long to get ready.")

    _starting = asyncio.ensure_future(go())
    try:
        return await _starting
    finally:
        if _starting.done() and _starting.exception() is not None:
            _starting = None


async def ensure_files(files: list[dict], on_progress=None) -> None:
    """Download the model files a job needs onto the pod (from Hugging Face, at datacenter speed)."""
    url = gate_url()
    todo = [{"url": f["url"], "dir": f["directory"], "name": f["name"]} for f in files if f.get("url")]
    if not url or not todo:
        return
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(url + "/prism/fetch", json={"files": todo, "hf_token": config.get("hf_token") or ""})
        r.raise_for_status()
        waiting = set(r.json().get("queued") or [])
        while waiting:
            g = (await c.get(url + "/prism/status")).json()
            _gate.update(g) if _gate else None
            dl = g.get("downloads") or {}
            failed = [f"{n}: {dl[n]['error']}" for n in waiting if dl.get(n, {}).get("status") == "error"]
            if failed:
                raise CloudError("Couldn't download to the cloud GPU: " + "; ".join(failed))
            waiting = {n for n in waiting if dl.get(n, {}).get("status") != "done"}
            done = sum(dl.get(n, {}).get("done", 0) for n in dl)
            total = sum(dl.get(n, {}).get("total", 0) for n in dl) or 1
            if on_progress:
                on_progress(done / total, f"Cloud GPU · Downloading models · {done / 2**30:.1f} of {total / 2**30:.1f} GB")
            touch()
            if waiting:
                await asyncio.sleep(3)


async def status() -> dict:
    """For Settings: the key, the pod, its setup, what it costs."""
    out = {"configured": bool(key()), "on": bool(config.get("cloud_on")), "routed": {"media": routed("media"), "chat": routed("chat")}}
    if not key():
        return out
    try:
        pod = await find_pod()
    except CloudError as e:
        return {**out, "error": str(e)}
    out["balance"] = await balance()
    if pod:
        out["pod"] = {k: pod.get(k) for k in ("id", "status", "cost", "gpu", "cloud", "mounts", "createdAt", "startedAt", "stopAt", "dataCenterId")}
        if pod.get("status") == "RUNNING":
            out["gate"] = await gate_status(pod)
        out["idle_minutes"] = round((time.time() - _last_use) / 60, 1)
    return out


async def watch():
    """Stop the pod when it's been idle for a while (nothing generating, no chat answering)."""
    from . import agent
    from .generate import generator
    while True:
        await asyncio.sleep(60)
        try:
            if not key() or not _pod or _pod.get("status") != "RUNNING":
                continue
            busy = any(j.status in ("running", "queued") for j in generator.jobs.values()) or any(
                not r.done for r in getattr(agent, "runs", {}).values() if hasattr(r, "done"))
            if busy:
                touch()
                continue
            idle = (time.time() - _last_use) / 60
            if idle >= float(config.get("cloud_idle_minutes") or 20):
                log.info("cloud GPU idle for %.0f min: stopping it", idle)
                await stop()
        except Exception as e:  # noqa: BLE001
            log.warning("cloud watch: %s", e)


def start_watch():
    global _watch
    if not _watch or _watch.done():
        _watch = asyncio.ensure_future(watch())
