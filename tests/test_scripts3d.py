"""The 3D models that run as their own process: Hunyuan3D 2.0 and the runner it shares with Hi3D."""
import asyncio
import sys

import pytest

from prism import config, hunyuan3d, procs, scripts3d


@pytest.fixture(autouse=True)
def here(monkeypatch):
    monkeypatch.setattr(procs, "HOST_EXEC", False)


def _run(tmp_path, body, **kw):
    script, out = tmp_path / "fake3d_make.py", tmp_path / "out.glb"
    script.write_text("import sys\nfrom pathlib import Path\n" + body, encoding="utf-8")
    return asyncio.run(scripts3d.run("Fake", sys.executable, script, [str(out)], out, **kw)), out


def test_progress_and_numbers_come_back(tmp_path):
    seen = []
    info, out = _run(tmp_path, "print('PROGRESS 0.5 Painting · step 1/2'.encode('ascii', 'replace').decode())\n"
                               "print('INFO took 35s peak_vram 8.4GB faces 39998')\nPath(sys.argv[1]).write_bytes(b'glb')\n",
                     on_progress=lambda p, text: seen.append((p, text.split()[0])))
    assert seen == [(0.5, "Painting")]
    assert info == {"took": "35", "peak_vram": "8.4", "faces": "39998"}
    assert out.read_bytes() == b"glb"


def test_errors_are_plain(tmp_path):
    with pytest.raises(scripts3d.ScriptError, match="Fake failed: no object here. .see data/logs/fake3d.log"):
        _run(tmp_path, "sys.exit('Error: no object here.')")
    with pytest.raises(scripts3d.ScriptError, match="ran out of graphics memory. Try a lower detail."):
        _run(tmp_path, "raise RuntimeError('CUDA out of memory')")
    with pytest.raises(scripts3d.ScriptError):  # it said nothing and made nothing
        _run(tmp_path, "pass")


def test_hunyuan3d_needs_all_its_files(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get", lambda k, *a: str(tmp_path) if k == "hunyuan3d_dir" else None)
    (tmp_path / "hy3dgen").mkdir()
    py = tmp_path / "python"
    py.write_text("")
    monkeypatch.setattr(hunyuan3d.system, "venv_python", lambda d: py)
    assert hunyuan3d.catalog_entries() == []
    w = tmp_path / "weights" / "tencent" / "Hunyuan3D-2"
    for f in ("hunyuan3d-dit-v2-0-turbo/model.fp16.safetensors", "hunyuan3d-paint-v2-0-turbo/unet/diffusion_pytorch_model.safetensors",
              "hunyuan3d-delight-v2-0/unet/diffusion_pytorch_model.safetensors"):
        (w / f).parent.mkdir(parents=True, exist_ok=True)
        (w / f).write_text("")
    assert [e["id"] for e in hunyuan3d.catalog_entries()] == [hunyuan3d.TURBO_ID]  # the standard one isn't there yet


def test_hunyuan3d_settings_stay_in_range():
    assert hunyuan3d.settings({}) == {"detail": 384, "faces": 40_000, "texture_size": 2048}
    # TRELLIS.2's numbers, from switching models or from an agent
    assert hunyuan3d.settings({"detail": 1536, "faces": 700_000, "texture_size": 8192}) == {"detail": 512, "faces": 100_000, "texture_size": 4096}
