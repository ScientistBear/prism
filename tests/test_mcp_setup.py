"""Adding Prism to Codex's config.toml: keeps the rest of the file, sets the long timeout, never clobbers."""

import tomllib

import pytest

from prism import mcp_setup

EXISTING = '''model = "some-model"
[mcp_servers.node_repl]
args = []
command = "/usr/lib/app/node_repl"

[mcp_servers.node_repl.env]
CODEX_HOME = "/home/me/.codex"

[desktop.appearanceDarkChromeTheme.fonts]
'''


@pytest.fixture
def codex_home(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    return tmp_path


def test_adds_prism_and_keeps_everything_else(codex_home):
    (codex_home / "config.toml").write_text(EXISTING)
    assert mcp_setup.codex()["added"] is False
    st = mcp_setup.codex_add()
    text = (codex_home / "config.toml").read_text(encoding="utf-8")
    assert text.startswith(EXISTING)  # untouched, byte for byte
    data = tomllib.loads(text)
    p = data["mcp_servers"]["prism"]
    assert p["args"] == [str(mcp_setup.SCRIPT)] and p["tool_timeout_sec"] == 3600
    assert data["mcp_servers"]["node_repl"]["env"]["CODEX_HOME"] == "/home/me/.codex"
    assert st["added"] and (codex_home / "config.toml.before-prism").read_text(encoding="utf-8") == EXISTING
    mcp_setup.codex_add()  # a second time changes nothing
    assert (codex_home / "config.toml").read_text(encoding="utf-8") == text


def test_new_codex_setup(codex_home):
    assert mcp_setup.codex()["found"] is True
    mcp_setup.codex_add()
    assert tomllib.loads((codex_home / "config.toml").read_text(encoding="utf-8"))["mcp_servers"]["prism"]["startup_timeout_sec"] == 30


def test_never_replaces_another_server_called_prism(codex_home):
    (codex_home / "config.toml").write_text('[mcp_servers.prism]\ncommand = "something-else"\n')
    with pytest.raises(RuntimeError, match="different MCP server"):
        mcp_setup.codex_add()
    assert "something-else" in (codex_home / "config.toml").read_text(encoding="utf-8")


def test_broken_config_left_alone(codex_home):
    (codex_home / "config.toml").write_text("this is = = not toml")
    with pytest.raises(RuntimeError, match="Couldn't read"):
        mcp_setup.codex_add()
    assert (codex_home / "config.toml").read_text(encoding="utf-8") == "this is = = not toml"
