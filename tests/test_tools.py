import asyncio
from pathlib import Path

from prism import chats
from prism.tools import Ctx
from prism.tools import code, misc


def ctx(ws: Path) -> Ctx:
    async def yes(*a):
        return True
    return Ctx(chat={"id": "t"}, mode="code", workspace=ws, sandbox=ws / ".sb", settings={}, emit=lambda e: None,
               cancel=asyncio.Event(), approve=yes)


def run(coro):
    return asyncio.run(coro)


def test_edit_file_accepts_pasted_line_numbers(tmp_path):
    (tmp_path / "m.py").write_text("def add(a, b):\n    return a - b\n")
    r = run(code.edit_file({"path": "m.py", "old_string": "    2      return a - b", "new_string": "    2      return a + b"}, ctx(tmp_path)))
    assert not r.error, r.text
    assert (tmp_path / "m.py").read_text(encoding="utf-8") == "def add(a, b):\n    return a + b\n"


def test_files_are_utf8_whatever_windows_uses(tmp_path):
    text = "Grüße, ノード 🎉 — “quotes”\n"
    assert not run(code.write_file({"path": "a.txt", "content": text}, ctx(tmp_path))).error
    assert (tmp_path / "a.txt").read_bytes() == text.encode("utf-8")
    assert not run(code.edit_file({"path": "a.txt", "old_string": "ノード", "new_string": "ノード2"}, ctx(tmp_path))).error
    assert "ノード2 🎉" in run(code.read_file({"path": "a.txt"}, ctx(tmp_path))).text


def test_edit_file_rejects_ambiguous(tmp_path):
    (tmp_path / "m.py").write_text("x = 1\nx = 1\n")
    r = run(code.edit_file({"path": "m.py", "old_string": "x = 1", "new_string": "x = 2"}, ctx(tmp_path)))
    assert r.error and "2 times" in r.text


def test_paths_cannot_escape_the_project(tmp_path):
    r = run(code.read_file({"path": "../../etc/passwd"}, ctx(tmp_path)))
    assert r.error and "outside the project" in r.text


def test_run_command_has_python_on_path(tmp_path):
    r = run(code.run_command({"command": "python -c 'print(6*7)'"}, ctx(tmp_path)))
    assert not r.error and "42" in r.text


def test_calculator():
    r = run(misc.calculator({"expression": "2^10 + sqrt(16)"}, None))
    assert r.text.endswith("= 1028")
    assert run(misc.calculator({"expression": "__import__('os')"}, None)).error


def test_history_rebuilds_tool_turns():
    msgs = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "parts": [
            {"type": "thinking", "text": "hmm"},
            {"type": "text", "text": "Let me look."},
            {"type": "tool", "name": "web_search", "args": {"query": "x"}, "result_text": "results"},
            {"type": "text", "text": "Done."},
        ]},
    ]
    out = chats.to_ollama(msgs, vision=False)
    assert [m["role"] for m in out] == ["user", "assistant", "tool", "assistant"]
    assert out[1]["tool_calls"][0]["function"]["name"] == "web_search"
    assert out[2]["content"] == "results" and out[3]["content"] == "Done."
