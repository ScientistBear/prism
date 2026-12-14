"""The agent loop keeps going when a model stops mid-task, and remembers its plan between rounds."""
import asyncio

import pytest

from prism import agent, chats, ollama
from prism.comfy import comfy


@pytest.mark.parametrize("text", [
    "Writing it out now:",
    "Now the real work: a compact WebGL2 voxel sandbox. **Writing it out now:**",
    "Let me write the files.",
    "I'll now create index.html and main.js.",
    "Next, I'll add the terrain generator",
    "",
])
def test_announced_work_counts_as_stalled(text):
    assert agent.stalled([{"type": "text", "text": text}])


@pytest.mark.parametrize("text", [
    "Done! Open index.html in your browser to play.",
    "Let me know if you'd like multiplayer next.",
    "Want me to add mobs as well?",
    "If you want, I'll add a save button.",
    "I'll keep that in mind.",
    "Run it with:\n```bash\npython3 -m http.server\n```",
])
def test_finished_replies_are_left_alone(text):
    assert not agent.stalled([{"type": "text", "text": text}])


def test_thinking_from_the_current_turn_is_kept_in_think_tags():
    msgs = [
        {"role": "user", "content": "old"},
        {"role": "assistant", "parts": [{"type": "thinking", "text": "old plan"}, {"type": "text", "text": "old answer"}]},
        {"role": "user", "content": "make a game"},
        {"role": "assistant", "parts": [
            {"type": "thinking", "text": "plan: one index.html"},
            {"type": "tool", "name": "list_dir", "args": {"path": "."}, "result_text": "(empty)"},
            {"type": "thinking", "text": "no node"},
            {"type": "text", "text": "Writing it out now:"},
            {"type": "nudge", "text": "carry on"},
        ]},
    ]
    out = chats.to_ollama(msgs, False, thinking="content")
    assert [m["role"] for m in out] == ["user", "assistant", "user", "assistant", "tool", "assistant", "user"]
    assert out[1]["content"] == "old answer"  # earlier turns: no reasoning
    assert out[3]["content"].startswith("<think>\nplan: one index.html\n</think>") and out[3]["tool_calls"]
    assert out[5]["content"] == "<think>\nno node\n</think>\n\nWriting it out now:"
    assert out[6] == {"role": "user", "content": "carry on"}

    field = chats.to_ollama(msgs, False, thinking="field")
    assert field[3]["thinking"] == "plan: one index.html" and field[3]["content"] == ""
    plain = chats.to_ollama(msgs, False)
    assert "think" not in plain[5]["content"] and "thinking" not in plain[3]


def _fake_model(monkeypatch, rounds):
    """Script what the model says each round; returns the payloads Prism sent."""
    sent = []

    async def chat_stream(payload):
        sent.append(payload)
        for ev in rounds[sum(1 for x in sent if "messages" in x) - 1]:
            yield ev

    async def list_models():
        return [{"name": "m"}]

    async def show(name):
        return {"tools": True, "thinking": True, "think_history": "content", "context_max": 32768}

    async def complete(model, messages, *a, **k):
        if "working memory" in messages[0]["content"]:
            sent.append({"compaction": messages})
            return "SUMMARY: building index.html; mesher done, next add input."
        return '{"title": "T"}'

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "list_models", list_models)
    monkeypatch.setattr(ollama, "show", show)
    monkeypatch.setattr(ollama, "complete", complete)
    monkeypatch.setattr(comfy, "cached_object_info", lambda: None)
    return sent


def _say(thinking="", text="", calls=None, reason="stop", tokens=10, out=5):
    ev = [{"message": {"thinking": thinking}}] if thinking else []
    if text:
        ev.append({"message": {"content": text}})
    if calls:
        ev.append({"message": {"tool_calls": calls}})
    ev.append({"done": True, "done_reason": reason, "prompt_eval_count": tokens, "eval_count": out})
    return ev


def _run(tmp_path, prompt="make a game", history=(), settings=None):
    async def go():
        chat = chats.new(mode="code", model="m", settings={"workspace": str(tmp_path), **(settings or {})})
        if history:
            chat["messages"].extend(history)
            chats.save(chat)
        run = await agent.start(chat["id"], {"id": "u1", "role": "user", "content": prompt, "attachments": []})
        await run.task
        return run, chats.get(chat["id"])["messages"][-1]
    return asyncio.run(go())


def test_model_that_stops_mid_task_is_told_to_carry_on(monkeypatch, tmp_path):
    sent = _fake_model(monkeypatch, [
        _say(thinking="plan: index.html with a mesher", text="Writing it out now:"),
        _say(calls=[{"function": {"name": "list_dir", "arguments": {"path": "."}}}]),
        _say(text="Done."),
    ])
    run, msg = _run(tmp_path)
    assert len(sent) == 3
    second = sent[1]["messages"]
    assert second[-1]["role"] == "user" and second[-1]["content"] == agent.NUDGE
    assert "<think>\nplan: index.html with a mesher\n</think>" in second[-2]["content"]
    kinds = [p["type"] for p in msg["parts"]]
    assert kinds == ["thinking", "text", "nudge", "tool", "text"]
    assert any(e["type"] == "nudge" for e in run.events)


def test_finished_reply_is_not_nudged(monkeypatch, tmp_path):
    sent = _fake_model(monkeypatch, [_say(text="Here's your game: open index.html.")])
    _run(tmp_path)
    assert len(sent) == 1


def test_nudges_are_limited(monkeypatch, tmp_path):
    sent = _fake_model(monkeypatch, [_say(text="Let me write it now.")] * 5)
    _run(tmp_path)
    assert len(sent) == 3  # the first try plus two nudges


def test_cut_off_reply_says_why(monkeypatch, tmp_path):
    # the reply alone filled the window: compacting the history wouldn't help
    sent = _fake_model(monkeypatch, [_say(text="<html>...", reason="length", tokens=1000, out=15500)])
    run, msg = _run(tmp_path)
    assert len(sent) == 1
    assert msg["notices"] and "context window" in msg["notices"][0]  # kept with the message


def test_full_window_is_compacted_and_the_round_retried(monkeypatch, tmp_path):
    sent = _fake_model(monkeypatch, [
        _say(thinking="long plan " * 50, reason="length", tokens=12000, out=4384),
        _say(text="Done."),
    ])
    run, msg = _run(tmp_path, prompt="make a voxel game")
    chats_sent = [x for x in sent if "messages" in x]
    assert len(chats_sent) == 2 and any("compaction" in x for x in sent)
    first = chats_sent[1]["messages"][1]
    assert first["role"] == "user" and first["content"].startswith(chats.SUMMARY_HEAD)
    assert "mesher done" in first["content"] and "make a voxel game" in first["content"]
    kinds = [p["type"] for p in msg["parts"]]
    assert kinds == ["thinking", "compact", "text"]
    assert [e["part"] and e["part"].get("pending") for e in run.events if e["type"] == "compact"] == [True, None]


def test_long_history_is_compacted_before_the_model_runs(monkeypatch, tmp_path):
    old = [{"id": "u0", "role": "user", "content": "earlier question"},
           {"id": "a0", "role": "assistant", "parts": [{"type": "text", "text": "x" * 60000}]}]
    sent = _fake_model(monkeypatch, [_say(text="Sure.")])
    run, msg = _run(tmp_path, prompt="next thing", history=old, settings={"num_ctx": 16384})
    chats_sent = [x for x in sent if "messages" in x]
    view = chats_sent[0]["messages"]
    assert view[1]["content"].startswith(chats.SUMMARY_HEAD) and "next thing" in view[1]["content"]
    assert all("x" * 1000 not in (m.get("content") or "") for m in view)
    assert msg["parts"][0]["type"] == "compact" and msg["parts"][0]["before"] > msg["parts"][0]["after"]


def test_prune_shrinks_old_rounds_only():
    big = "y" * 5000
    msgs = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "<think>\nold plan\n</think>\n\n", "tool_calls": [{"function": {"name": "write_file", "arguments": {"path": "a.js", "content": big}}}]},
        {"role": "tool", "tool_name": "write_file", "content": big},
        {"role": "assistant", "content": "<think>\nnew plan\n</think>\n\n", "tool_calls": [{"function": {"name": "write_file", "arguments": {"path": "b.js", "content": big}}}]},
        {"role": "tool", "tool_name": "write_file", "content": big},
    ]
    p1 = chats.prune(msgs, 1)
    assert p1[1]["tool_calls"][0]["function"]["arguments"] == {"path": "a.js", "content": "[5,000 characters, left out to save context]"}
    assert len(p1[2]["content"]) < 1700 and "old plan" in p1[1]["content"]
    assert p1[3] == msgs[3] and p1[4] == msgs[4]  # the latest round is untouched
    assert msgs[1]["tool_calls"][0]["function"]["arguments"]["content"] == big  # the original isn't changed
    p2 = chats.prune(msgs, 2)
    assert "old plan" not in p2[1]["content"] and "new plan" in p2[3]["content"]


def test_compaction_replaces_what_came_before_it():
    msgs = [
        {"role": "user", "content": "make a game"},
        {"role": "assistant", "parts": [
            {"type": "tool", "name": "list_dir", "args": {}, "result_text": "old listing"},
            {"type": "compact", "summary": "S1"},
            {"type": "thinking", "text": "now the mesher"},
            {"type": "tool", "name": "read_file", "args": {"path": "a"}, "result_text": "kept"},
        ]},
    ]
    view = chats.to_ollama(msgs, False, thinking="content")
    assert view[0]["role"] == "user" and "S1" in view[0]["content"] and "make a game" in view[0]["content"]
    assert "old listing" not in str(view) and view[-1]["content"] == "kept"
    assert view[1]["content"].startswith("<think>\nnow the mesher")
    # a later turn: the new request comes after the summary on its own, not inside it
    later = msgs + [{"role": "user", "content": "add mobs"}]
    v2 = chats.to_ollama(later, False)
    assert "make a game" in v2[0]["content"] and "add mobs" not in v2[0]["content"] and v2[-1]["content"] == "add mobs"


def test_effort_goes_to_templates_that_take_it():
    qwen = {"template": "{%- set e = reasoning_effort|default('xhigh') %}</think>", "template_source": "gguf_chat_template"}
    levels = ollama._effort_levels(qwen, ["thinking", "tools"])
    info = {"effort_levels": levels}
    assert ollama.think_value(info, True, "medium") == "medium"
    assert ollama.think_value(info, True, "low") == "low"
    assert ollama.think_value(info, True, "high") is True  # the template's own xhigh; "high" would crash it
    assert ollama.think_value(info, False, "medium") is False
    assert ollama._think_history(qwen, ["thinking"]) == "content"
    plain = {"template": "{{ if .Thinking }}{{ .Thinking }}{{ end }}", "template_source": "go_template"}
    assert ollama._effort_levels(plain, ["thinking"]) is None
    assert ollama.think_value({"effort_levels": None}, True, "low") is True
    assert ollama._think_history(plain, ["thinking"]) == "field"


def test_chat_sends_the_chosen_effort(monkeypatch, tmp_path):
    sent = _fake_model(monkeypatch, [_say(text="Hi there.")])

    async def show(name):
        return {"tools": True, "thinking": True, "think_history": "content", "context_max": 32768,
                "effort_levels": {"low": "low", "medium": "medium", "high": True}}
    monkeypatch.setattr(ollama, "show", show)
    _run(tmp_path)
    assert sent[0]["think"] == "medium"


def test_effort_follows_a_template_without_medium():
    # Qwen4's template rejects "medium" outright: Prism's three levels map onto its low/high/xhigh
    tpl = ("{%- if reasoning_effort is not none and reasoning_effort not in ('xhigh', 'high', 'low', 'off') -%}"
           "{{- raise_exception('Unexpected reasoning effort') -}}{%- endif -%}")
    info = {"effort_levels": ollama._effort_levels({"template": tpl}, ["thinking", "tools"])}
    assert ollama.think_value(info, True, "low") == "low"
    assert ollama.think_value(info, True, "medium") == "high"
    assert ollama.think_value(info, True, "high") == "xhigh"
    assert ollama.think_value(info, False, "medium") is False
