"""Speech: long text is split at sentence ends, and replies are read without their Markdown."""
from prism import tts


def test_short_text_is_one_passage():
    assert tts.split_text("Hello there.") == ["Hello there."]
    assert tts.split_text("   ") == []


def test_long_text_splits_at_sentence_ends_within_the_limit():
    text = " ".join(f"This is sentence number {i}, which has a few words in it." for i in range(40))
    parts = tts.split_text(text, limit=200)
    assert len(parts) > 5
    assert all(len(p) <= 200 for p in parts)
    assert all(p.endswith(".") for p in parts)
    assert " ".join(parts) == text  # nothing lost or reordered


def test_one_huge_sentence_still_fits():
    parts = tts.split_text("word, " * 300, limit=150)
    assert all(len(p) <= 150 for p in parts) and len(parts) > 5


def test_markdown_is_read_as_words():
    md = "## Result\n\nHere is **the** [answer](http://x).\n\n```python\nprint(1)\n```\n\n- first `item`\n- second"
    said = tts.speakable(md)
    assert "Result" in said and "the answer" in said and "first item" in said
    assert "print(1)" not in said and "http" not in said and "*" not in said and "#" not in said


def test_qwen_request_names_speaker_and_falls_back_to_auto_language():
    q = tts.BACKENDS["qwen3"]
    assert q.form("Hi.", None, 1.0, 7, "Ryan", "Klingon") == {"text": "Hi.", "seed": "7", "speaker": "Ryan", "language": "Auto"}
    assert q.form("Hi.", "calm", 1.0, 7, None, "Japanese")["language"] == "Japanese"


def test_breeze_request_sends_guidance_but_no_language():
    f = tts.BACKENDS["breeze2"].form("Hi.", "calm", 4.0, 1, None, "English")
    assert f["cfg_scale"] == "4.0" and f["instruction"] == "calm" and "language" not in f and "speaker" not in f
