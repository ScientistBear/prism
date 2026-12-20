"""The Code agent's self-testing tools: test-runner detection, failing runs, and the page checker."""

import asyncio
import os
import sys
from pathlib import Path

import pytest

from prism.tools import Ctx
from prism.tools.testing import _detect, check_page, find_browser, run_tests


def _ctx(tmp: Path) -> Ctx:
    async def approve(*a):
        return True
    return Ctx(chat={"id": "t"}, mode="code", workspace=tmp, sandbox=tmp / ".sandbox", settings={},
               emit=lambda e: None, cancel=asyncio.Event(), approve=approve)


def test_detects_runners(tmp_path):
    assert _detect(tmp_path) is None
    (tmp_path / "package.json").write_text('{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}')
    assert _detect(tmp_path) is None  # npm's placeholder isn't a test suite
    (tmp_path / "package.json").write_text('{"scripts": {"test": "vitest run"}}')
    assert _detect(tmp_path)[0] == "npm test"
    (tmp_path / "package.json").unlink()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_a():\n    pass\n")
    assert "pytest" in _detect(tmp_path)[0]


def test_failing_tests_fail(tmp_path, monkeypatch):
    # the project's own `python` comes first on PATH; here that's the one running these tests (it has pytest)
    monkeypatch.setenv("PATH", os.pathsep.join([os.path.dirname(sys.executable), os.environ.get("PATH", "")]))
    (tmp_path / "test_x.py").write_text("def test_bad():\n    assert 1 == 2\n")
    r = asyncio.run(run_tests({}, _ctx(tmp_path)))
    assert r.error and "FAILED" in r.text.splitlines()[0]
    (tmp_path / "test_x.py").write_text("def test_good():\n    assert 1 == 1\n")
    r = asyncio.run(run_tests({}, _ctx(tmp_path)))
    assert not r.error and "PASSED" in r.text.splitlines()[0]


@pytest.mark.skipif(not find_browser(), reason="no Chromium on this machine")
def test_check_page_reports_errors(tmp_path):
    (tmp_path / "index.html").write_text("<title>T</title><button id=b onclick=\"this.textContent='hit'\">go</button>"
                                         "<script>console.error('boom'); nope();</script>")
    r = asyncio.run(check_page({"path": "index.html", "actions": [{"click": "#b"}], "eval": "document.getElementById('b').textContent"}, _ctx(tmp_path)))
    assert "Uncaught exceptions: 1" in r.text and "boom" in r.text
    assert 'eval result: "hit"' in r.text
    assert r.look and Path(r.look[0]).exists() and r.display["ok"] is False
