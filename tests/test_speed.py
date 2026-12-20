"""Things that keep Prism quick on a slower computer."""
import io
import json
import socket
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from prism import config, system


def test_a_closed_port_on_this_computer_is_known_at_once():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        open_port = s.getsockname()[1]
        system._listen_cache = (0.0, frozenset())  # another test may have looked a moment ago
        assert not system.port_closed(f"http://127.0.0.1:{open_port}/health")
    with socket.socket() as s:  # a port that was free a moment ago
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    system._listen_cache = (0.0, frozenset())
    t = time.monotonic()
    closed = system.port_closed(f"http://127.0.0.1:{free}/health")
    assert time.monotonic() - t < 0.5
    # only Windows needs (and has) the table; elsewhere a refused connection is instant anyway
    assert closed is system.WINDOWS
    assert not system.port_closed("https://box.tail1234.ts.net:8420/api/share/x")  # not this computer


@pytest.mark.skipif(not system.WINDOWS, reason="Windows only")
def test_windows_sees_its_listening_ports():
    with socket.socket(socket.AF_INET6) as s:
        s.bind(("::1", 0))
        s.listen()
        system._listen_cache = (0.0, frozenset())
        assert s.getsockname()[1] in system._listening_ports()


def _png(w=800, h=600):
    b = io.BytesIO()
    Image.new("RGBA", (w, h), (200, 120, 40, 255)).save(b, "PNG")
    return b.getvalue()


def test_3d_tiles_keep_a_still_of_their_model():
    from prism.server import app
    c = TestClient(app, base_url="http://127.0.0.1:8420")
    gid = "g_0123456789"
    config.GALLERY_DIR.mkdir(parents=True, exist_ok=True)
    (config.GALLERY_DIR / f"{gid}.glb").write_bytes(b"glTF")
    (config.GALLERY_DIR / f"{gid}.json").write_text(json.dumps({"id": gid, "kind": "3d", "file": f"{gid}.glb", "created": 1}), encoding="utf-8")
    try:
        assert c.get(f"/media/poster/{gid}.webp").status_code == 404
        r = c.put(f"/api/gallery/{gid}/poster", content=_png(), headers={"content-type": "image/png"})
        assert r.status_code == 200, r.text
        url = r.json()["poster"]
        item = next(i for i in c.get("/api/gallery?kind=3d").json()["items"] if i["id"] == gid)
        assert item["poster"] == url
        got = c.get(url)
        assert got.status_code == 200 and got.headers["content-type"] == "image/webp"
        assert max(Image.open(io.BytesIO(got.content)).size) <= 640
        # only real pictures, only for 3D models, only gallery ids
        assert c.put(f"/api/gallery/{gid}/poster", content=b"not a picture").status_code == 400
        assert c.put("/api/gallery/g_ffffffffff/poster", content=_png()).status_code == 404
        assert c.put("/api/gallery/..%2Fsettings/poster", content=_png()).status_code == 404
        assert c.get("/media/poster/..%2Fsettings.webp").status_code == 404
        # and it goes when the model does
        assert c.delete(f"/api/gallery/{gid}").json() == {"ok": True}
        assert c.get(f"/media/poster/{gid}.webp").status_code == 404
    finally:
        for p in config.GALLERY_DIR.glob(f"{gid}.*"):
            p.unlink()
