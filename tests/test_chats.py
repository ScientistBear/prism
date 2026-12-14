"""Temporary chats: hidden from the list, gone for good once deleted, and cleaned up if left behind."""
import time

from prism import agent, chats


def test_temporary_chat_is_not_listed():
    c = chats.new("chat", temporary=True)
    keep = chats.new("chat")
    ids = {x["id"] for x in chats.list_all()}
    assert c["temporary"] and c["id"] not in ids and keep["id"] in ids
    chats.delete(c["id"]); chats.delete(keep["id"])


def test_deleted_chat_is_not_written_back():
    c = chats.new("chat", temporary=True)
    chats.delete(c["id"])
    chats.save(c)  # a reply still finishing saves its chat
    assert chats.get(c["id"]) is None


def test_stale_temporary_chats_are_purged():
    old = chats.new("chat", temporary=True)
    fresh = chats.new("chat", temporary=True)
    old["updated"] = time.time() - 7 * 3600
    with chats._lock:  # write the old timestamp without save() refreshing it
        chats._path(old["id"]).write_text(__import__("json").dumps(old))
    chats.purge_temporary(older_than=6 * 3600)
    assert chats.get(old["id"]) is None and chats.get(fresh["id"]) is not None
    chats.delete(fresh["id"])


def test_temporary_chat_leaves_memories_out():
    s = {"system_prompt": ""}
    temp = agent.system_prompt({"mode": "chat", "temporary": True, "settings": {}}, "m", s, True)
    assert "temporary chat" in temp
