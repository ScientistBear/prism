"""The RunPod client: what it asks RunPod for, and how cloud mode routes Prism's engines (no real calls)."""

import asyncio
import base64
import json

import httpx
import pytest

from prism import cloud, config


class FakeRunPod:
    def __init__(self):
        self.calls = []
        self.pods = {}

    def handler(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        self.calls.append((req.method, req.url.path, dict(req.url.params), body, req.headers.get("authorization")))
        p = req.url.path.removeprefix("/v2")
        if p == "/catalog/gpus":
            return httpx.Response(200, json={"gpus": [
                {"id": "NVIDIA GeForce RTX 4090", "name": "RTX 4090", "memory": 24, "secure": True, "community": True,
                 "price": {"secure": 0.69, "community": 0.34}, "availability": "HIGH"},
                {"id": "NVIDIA H100 80GB HBM3", "name": "H100 SXM", "memory": 80, "secure": True, "community": False,
                 "price": {"secure": 2.69, "community": None}, "availability": "LOW"},
                {"id": "NVIDIA A40", "name": "A40", "memory": 48, "secure": True, "community": True,
                 "price": {"secure": 0.4, "community": 0.35}, "availability": "NONE"}]})
        if p == "/billing/balance":
            return httpx.Response(200, json={"balanceAmount": 12.5, "billingMode": "PREPAID"})
        if p == "/pods" and req.method == "POST":
            pod = {"id": "pod123abc", "name": body["name"], "status": "PROVISIONING", "cost": 0.69, "gpu": body["gpu"]}
            self.pods[pod["id"]] = pod
            return httpx.Response(201, json=pod)
        if p == "/pods" and req.method == "GET":
            return httpx.Response(200, json=list(self.pods.values()))
        if p.startswith("/pods/") and p.endswith("/action"):
            pod = self.pods[p.split("/")[2]]
            pod["status"] = {"stop": "EXITED", "start": "STARTING"}[body["action"]]
            return httpx.Response(200, json=pod)
        if p.startswith("/pods/") and req.method == "DELETE":
            self.pods.pop(p.split("/")[2], None)
            return httpx.Response(204)
        if p.startswith("/pods/"):
            pod = self.pods.get(p.split("/")[2])
            return httpx.Response(200, json=pod) if pod else httpx.Response(404, json={"message": "pod not found"})
        return httpx.Response(404)


@pytest.fixture
def rp(monkeypatch):
    fake = FakeRunPod()
    real = httpx.AsyncClient
    monkeypatch.setattr(cloud.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(fake.handler), **kw))
    config.save({"runpod_api_key": "rk_test", "cloud_pod_id": "", "cloud_token": "", "cloud_on": False})
    cloud._gpus = (0.0, [])
    yield fake
    config.save({"runpod_api_key": "", "cloud_pod_id": "", "cloud_token": "", "cloud_on": False})
    config.OVERRIDES.clear()


def test_gpus_cheapest_available_first(rp):
    gs = asyncio.run(cloud.gpus())
    assert [g["name"] for g in gs] == ["RTX 4090", "H100 SXM", "A40"]  # none left goes last
    assert gs[1]["community"] is None and gs[0]["community"] == 0.34
    method, path, params, _, auth = rp.calls[0]
    assert path == "/v2/catalog/gpus" and params["product"] == "POD" and auth == "Bearer rk_test"


def test_create_pod_body(rp):
    pod = asyncio.run(cloud.create("NVIDIA GeForce RTX 4090", "COMMUNITY", 50))
    assert pod["id"] == "pod123abc" and config.get("cloud_pod_id") == "pod123abc"
    body = next(c[3] for c in rp.calls if c[0] == "POST")
    assert body["gpu"]["id"] == "NVIDIA GeForce RTX 4090" and body["cloud"] == "COMMUNITY"
    assert body["mounts"] == {"persistent": {"size": 50, "path": "/workspace"}} and body["ports"] == ["8000/http"]
    tok = config.get("cloud_token")
    assert len(tok) > 20 and body["env"]["PRISM_TOKEN"] == tok
    assert b"aiohttp" in base64.b64decode(body["env"]["PRISM_GATE"]) and b"ComfyUI" in base64.b64decode(body["env"]["PRISM_BOOT"])
    assert body["stopAt"].endswith("Z") and len(json.dumps(body)) < 100_000  # RunPod's body limit
    assert cloud.gate_url(pod) == f"https://pod123abc-8000.proxy.runpod.net/t/{tok}"


def test_never_rents_a_pod_by_itself(rp):
    with pytest.raises(cloud.CloudError, match="Start one in Settings"):
        asyncio.run(cloud.start())
    assert not any(c[0] == "POST" and c[1] == "/v2/pods" for c in rp.calls)


def test_stop_start_delete(rp):
    asyncio.run(cloud.create("NVIDIA GeForce RTX 4090"))
    rp.pods["pod123abc"]["status"] = "RUNNING"
    config.OVERRIDES["comfy_url"] = "https://x/comfy"
    asyncio.run(cloud.stop())
    assert rp.pods["pod123abc"]["status"] == "EXITED" and "comfy_url" not in config.OVERRIDES  # back to this computer
    asyncio.run(cloud.start())
    assert rp.pods["pod123abc"]["status"] == "STARTING"
    asyncio.run(cloud.delete())
    assert not rp.pods and not config.get("cloud_pod_id") and not config.get("cloud_token")


def test_routing_only_what_you_chose(rp):
    asyncio.run(cloud.create("NVIDIA GeForce RTX 4090"))
    config.save({"cloud_on": True, "cloud_media": True, "cloud_chat": False})
    cloud.route()
    assert config.get("comfy_url").endswith("/comfy") and "proxy.runpod.net" in config.get("comfy_url")
    assert config.get("ollama_url") == config.load()["ollama_url"]  # chat stays here
    assert "proxy" not in json.dumps(config.load())  # the cloud addresses are never saved
    cloud.unroute()
    assert config.get("comfy_url") == config.load()["comfy_url"]


def test_bad_key(monkeypatch):
    real = httpx.AsyncClient
    monkeypatch.setattr(cloud.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(401)), **kw))
    config.save({"runpod_api_key": "wrong"})
    try:
        with pytest.raises(cloud.CloudError, match="didn't accept"):
            asyncio.run(cloud.find_pod())
    finally:
        config.save({"runpod_api_key": ""})
