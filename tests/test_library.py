"""Hugging Face GGUF listing and pull-error wording (no network)."""
from prism.downloads import explain_pull_error
from prism.library import group_quants

GB = 1 << 30


def f(name, gb):
    return {"rfilename": name, "size": int(gb * GB)}


def by_quant(siblings):
    return {q["quant"]: q for q in group_quants(siblings)}


def test_single_files():
    qs = by_quant([f("Qwen3-0.6B-Q4_K_M.gguf", 0.4), f("Qwen3-0.6B-UD-Q4_K_XL.gguf", 0.4), f("README.md", 0)])
    assert set(qs) == {"Q4_K_M", "UD-Q4_K_XL"}
    assert not qs["Q4_K_M"]["split"]


def test_split_styles_are_summed_and_marked():
    qs = by_quant([
        f("Q4_K_M/M-Q4_K_M-00001-of-00002.gguf", 40), f("Q4_K_M/M-Q4_K_M-00002-of-00002.gguf", 30),
        f("M.Q5_K_M.gguf.part1of2", 42), f("M.Q5_K_M.gguf.part2of2", 41),
        f("M.Q2_K.gguf", 75),
    ])
    assert qs["Q4_K_M"]["split"] and round(qs["Q4_K_M"]["size"] / GB) == 70
    assert qs["Q5_K_M"]["split"] and len(qs["Q5_K_M"]["files"]) == 2
    assert not qs["Q2_K"]["split"]


def test_variants_stay_apart_and_extras_are_dropped():
    qs = by_quant([
        f("M-IQ4_XS-00001-of-00002.gguf", 45), f("M-IQ4_XS-00002-of-00002.gguf", 45),
        f("M-IQ4_XS-MTP-00001-of-00002.gguf", 46), f("M-IQ4_XS-MTP-00002-of-00002.gguf", 46),
        f("M-MTP-draft.gguf", 4), f("mmproj-M-F16.gguf", 1), f("M.imatrix.gguf", 0.1),
    ])
    assert set(qs) == {"IQ4_XS", "IQ4_XS-MTP"}
    # a repo of nothing but a draft model still lists it
    assert set(by_quant([f("tiny-draft-Q8_0.gguf", 0.5)])) == {"Q8_0"}


def test_pull_errors_explained():
    gated = explain_pull_error("hf.co/a/b:Q4_K_M", 'pull model manifest: 401: {"error":"Invalid username or password."}')
    assert gated.startswith("a/b is gated")
    split = explain_pull_error("huggingface.co/a/b:Q4_K_M", "400: This repository only contains sharded GGUF files.")
    assert "split into several files" in split
    assert explain_pull_error("qwen3:8b", "file does not exist") == "file does not exist"
