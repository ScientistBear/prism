"""Template conversion: every official image/video template should become a valid API prompt."""
import json
from pathlib import Path

import pytest

from prism import catalog, config, workflow as W

OI_CACHE = Path(__file__).resolve().parent.parent / "data" / "cache" / "object_info.json"


def _oi():
    if not OI_CACHE.exists():
        pytest.skip("needs data/cache/object_info.json (start Prism once with ComfyUI)")
    return json.loads(OI_CACHE.read_text(encoding="utf-8"))


def _templates():
    td = catalog.templates_dir()
    if not td:
        pytest.skip("ComfyUI workflow templates not installed")
    index = json.loads((td / "index.json").read_text(encoding="utf-8"))
    for cat in index:
        if cat.get("title") in ("Image", "Video", "Image Tools", "Video Tools"):
            for t in cat["templates"]:
                if t.get("openSource") is not False:
                    yield td, t["name"]


def test_most_templates_convert_and_validate():
    oi = _oi()
    ok, bad = 0, []
    for td, name in _templates():
        wf = json.loads((td / f"{name}.json").read_text(encoding="utf-8"))
        try:
            flat = W.convert(wf, oi)
        except W.ConvertError:
            bad.append(name)
            continue
        if flat.prompt and not W.validate(flat.prompt, oi):
            ok += 1
        else:
            bad.append(name)
    assert ok >= 190, f"only {ok} templates validated; failing: {bad[:20]}"


def test_known_template_params():
    oi = _oi()
    td = catalog.templates_dir()
    if not td or not (td / "video_wan2_2_5B_ti2v.json").exists():
        pytest.skip("template missing")
    wf = json.loads((td / "video_wan2_2_5B_ti2v.json").read_text(encoding="utf-8"))
    flat = W.convert(wf, oi)
    p = W.find_params(flat, oi)
    for k in ("prompt", "negative_prompt", "width", "height", "length", "fps", "seed", "steps"):
        assert k in p, k
    out = W.apply_params(flat.prompt, p, {"prompt": "a red fox", "width": 640, "height": 352, "seed": 7})
    texts = [n["inputs"].get("text") for n in out.values() if n["class_type"] == "CLIPTextEncode"]
    assert "a red fox" in texts
    # the bypassed start-image loader is only part of the graph when asked for
    assert not any(n["class_type"] == "LoadImage" for n in flat.prompt.values())
    flat2 = W.convert(wf, oi, enable=set(flat.bypassed_images))
    assert any(n["class_type"] == "LoadImage" for n in flat2.prompt.values())


def test_widget_mapping_handles_seed_control_and_new_widgets():
    info = {"input": {"required": {
        "seed": ["INT", {"default": 0, "control_after_generate": True}],
        "steps": ["INT", {"default": 20, "min": 1, "max": 100}],
        "mode": [["a", "b"], {"default": "a"}],
        "added_later": ["BOOLEAN", {"default": True}],
        "cfg": ["FLOAT", {"default": 7.0}],
    }}, "input_order": {"required": ["seed", "steps", "mode", "added_later", "cfg"]}}
    got = W._map_widgets(info, [123, "randomize", 30, "b", 4.5])
    assert got == {"seed": 123, "steps": 30, "mode": "b", "added_later": True, "cfg": 4.5}


def test_multi_type_widget_keeps_later_values_in_place():
    # LTX's empty audio latent: frame_rate accepts "FLOAT,INT" and is a FLOAT widget. Missing it
    # shifted the saved 25 fps into batch_size, which crashed every LTX video.
    info = {"input": {"required": {
        "frames_number": ["INT", {"default": 97, "min": 1, "max": 1000}],
        "frame_rate": ["FLOAT,INT", {"default": 25.0, "widgetType": "FLOAT", "min": 1.0, "max": 1000.0}],
        "batch_size": ["INT", {"default": 1, "min": 1, "max": 4096}],
        "audio_vae": ["VAE", {}],
    }}}
    assert W._map_widgets(info, [97, 25, 1]) == {"frames_number": 97, "frame_rate": 25, "batch_size": 1}
    # a multi-type input without a widgetType is only a socket
    sock = {"input": {"required": {"bboxes": ["BOUNDING_BOX,ARRAY,STRING", {}], "width": ["INT", {"default": 1024}]}}}
    assert W._map_widgets(sock, [512]) == {"width": 512}


def test_size_feeding_a_derived_input_is_set_once():
    # LTX runs its first pass at half size: the latent's width is wired to width/2 of the real knob.
    # Setting the latent directly as well would double the final size after the 2x upscaler.
    prompt = {
        "w": {"class_type": "PrimitiveInt", "inputs": {"value": 1024}},
        "half": {"class_type": "ComfyMathExpression", "inputs": {"expression": "a/2", "values.a": ["w", 0]}},
        "lat": {"class_type": "EmptyLTXVLatentVideo", "inputs": {"width": ["half", 1], "height": 512, "length": 97, "batch_size": 1}},
    }
    targets = {"w"}
    assert W._fed_by(prompt, prompt["lat"]["inputs"]["width"], targets)
    assert not W._fed_by(prompt, prompt["lat"]["inputs"]["height"], targets)


def test_ltx_template_maps_to_a_valid_prompt():
    oi = _oi()
    td = catalog.templates_dir()
    p = td / "video_ltx2_5_t2v.json" if td else None
    if not p or not p.exists():
        pytest.skip("LTX-2.5 template not installed")
    flat = W.convert(json.loads(p.read_text(encoding="utf-8")), oi)
    audio = [n for n in flat.prompt.values() if n["class_type"] == "LTXVEmptyLatentAudio"]
    assert audio and all(n["inputs"].get("batch_size") == 1 for n in audio)
    params = W.find_params(flat, oi)
    assert all(not isinstance(flat.prompt[f]["inputs"].get(nm), list) or flat.prompt[f]["class_type"] == "PrimitiveInt"
               for f, nm in params["width"].targets)
    assert {flat.prompt[f]["class_type"] for f, _ in params["length"].targets} >= {"EmptyLTXVLatentVideo", "LTXVEmptyLatentAudio"}


def test_subgraph_label_beats_its_generic_name():
    # FLUX 3's negative prompt input is named "text" but labelled "negative_prompt"
    assert W._match_synonym({"negative_prompt"}) == "negative_prompt"
    assert W._match_synonym({"positive_prompt"}) == "prompt"
    assert W._match_synonym({"text"}) == "prompt"
    oi = _oi()
    td = catalog.templates_dir()
    p = td / "image_flux3_klein_t2i.json" if td else None
    if not p or not p.exists():
        pytest.skip("FLUX 3 template not installed")
    flat = W.convert(json.loads(p.read_text(encoding="utf-8")), oi)
    params = W.find_params(flat, oi)
    neg = {f for f, _ in params.get("negative_prompt", W.ParamInfo(targets=[])).targets}
    assert not ({f for f, _ in params["prompt"].targets} & neg)
    assert all(flat.prompt[f]["class_type"] != "CLIPTextEncode" or "Negative" not in flat.prompt[f]["_meta"]["title"]
               for f, _ in params["prompt"].targets)


def test_audio_templates_get_sound_or_music_tasks():
    from prism import catalog
    assert catalog._task(["Text to Audio"], "audio", "none") == "sound"
    assert catalog._task(["Text to Music"], "audio", "none") == "music"
    assert catalog._task(["Music Cover"], "audio", "required") == "audio-other"
    assert W._match_synonym({"user_input"}) == "prompt"
    assert W._match_synonym({"reprompt_category"}) == "category"
    assert W._match_synonym({"duration"}) == "duration"


def test_fibo_edit_runs_on_the_older_text_node_and_keeps_its_enhancer():
    import json as _json
    from prism.generate import _with_negative
    cache = config.ROOT / "data" / "cache" / "object_info.json"
    if not cache.exists():
        pytest.skip("needs ComfyUI's node list")
    oi = {k: v for k, v in _json.loads(cache.read_text(encoding="utf-8")).items() if k != "TextGenerateV2"}
    if "TextEncodeFibo2" not in oi:
        pytest.skip("this ComfyUI has no Fibo 2.0")
    wf = _json.loads((config.ROOT / "workflows" / "image_fibo2_edit_dev_pe.json").read_text(encoding="utf-8"))
    flat = W.convert(wf, oi)
    assert W.validate(flat.prompt, oi) == []
    gen = next(n for n in flat.prompt.values() if n["class_type"] == "TextGenerate")
    assert isinstance(gen["inputs"]["image"], list) and gen["inputs"]["sampling_mode.temperature"] == 0.3
    params = W.find_params(flat, oi)
    out = W.apply_params(flat.prompt, params, {"prompt": "make the hat blue", "reprompt": False})
    assert out["13"]["inputs"]["value"] == "make the hat blue" and isinstance(out["4"]["inputs"]["prompt"], list)
    assert out["15"]["inputs"]["switch"] is False
    neg = _json.loads(_with_negative(params["negative_prompt"].default, "blurry"))
    assert neg["short_description"] == "blurry" and neg["objects"]
    assert _with_negative("", "blurry") == "blurry"


def test_plain_lists_are_wrapped_and_example_boxes_dropped():
    prompt = {"1": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
              "2": {"class_type": "CreateBoundingBoxes", "inputs": {"background": ["1", 0], "editor_state": [{"x": 1, "metadata": {"desc": "dress"}}]}},
              "3": {"class_type": "Other", "inputs": {"points": [[1, 2], [3, 4]]}}}
    W._substitute_frontend_nodes(prompt)
    assert prompt["2"]["inputs"] == {"background": ["1", 0], "editor_state": {"__value__": []}}
    assert prompt["3"]["inputs"]["points"] == {"__value__": [[1, 2], [3, 4]]}


def test_vision_encoder_gets_only_the_frames_the_model_uses():
    from prism.workflow import vision_first_frames
    prompt = {
        "127": {"class_type": "LoadVideo", "inputs": {"file": "in.mp4"}},
        "128": {"class_type": "GetVideoComponents", "inputs": {"video": ["127", 0]}},
        "129": {"class_type": "ImageFromBatch", "inputs": {"image": ["128", 0], "batch_index": 0, "length": 97}},
        "131": {"class_type": "ResizeImageMaskNode", "inputs": {"input": ["129", 0]}},
        "119": {"class_type": "CLIPVisionEncode", "inputs": {"clip_vision": ["117", 0], "image": ["131", 0], "crop": "center"}},
        "115": {"class_type": "HunyuanVideo15ImageToVideo", "inputs": {"start_image": ["131", 0], "clip_vision_output": ["119", 0], "batch_size": 1}},
    }
    vision_first_frames(prompt)
    assert prompt["119"]["inputs"]["image"] == ["119_frames", 0]
    assert prompt["119_frames"]["inputs"] == {"image": ["131", 0], "batch_index": 0, "length": 1}
    assert prompt["115"]["inputs"]["start_image"] == ["131", 0]  # the video model still gets every frame
    # a picture (not a video) is left alone
    pic = {"1": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
           "2": {"class_type": "CLIPVisionEncode", "inputs": {"image": ["1", 0]}}}
    vision_first_frames(pic)
    assert pic["2"]["inputs"]["image"] == ["1", 0] and len(pic) == 2


def _node(kind, title="", **inputs):
    return {"class_type": kind, "inputs": inputs, "_meta": {"title": title}}


def _flat(prompt):
    return W.Flat(prompt=prompt, ui_nodes={}, boundary={}, sg_inputs={}, bypassed_images=[])


def test_steps_that_are_off_dont_ask_for_their_models_but_turbo_stays():
    oi = {"Save": {"output_node": True}}
    prompt = {"1": _node("Save", x=["2", 0]), "2": _node("ComfySwitchNode", switch=["3", 0], on_false=["4", 0], on_true=["5", 0]),
              "3": _node("PrimitiveBoolean", "Boolean (enable latent upscale)", value=False),
              "4": _node("ComfySwitchNode", switch=["6", 0], on_false=["7", 0], on_true=["8", 0]),
              "5": _node("LatentUpscaleModelLoader", model_name="extra.safetensors"),
              "6": _node("PrimitiveBoolean", "Boolean (Turbo mode)", value=False), "7": _node("UNETLoader"), "8": _node("LoraLoaderModelOnly")}
    slim = W.resolve_switches(prompt, oi, keep_ids={"6"})
    assert set(slim) == {"1", "4", "6", "7", "8"} and slim["1"]["inputs"]["x"] == ["4", 0]
    assert set(W.resolve_switches(prompt, oi)) == {"1", "7"}  # nothing kept: every fixed switch is settled


def test_song_models_take_a_description_lyrics_and_length():
    text = {"input": {"required": {"caption": ["STRING", {}], "lyrics": ["STRING", {}], "duration": ["FLOAT", {}]}}}
    old = {"input": {"required": {"tags": ["STRING", {}], "lyrics": ["STRING", {}]}}}
    prompt = {"1": _node("PrimitiveStringMultiline", "Caption", value="theirs"), "2": _node("PrimitiveStringMultiline", "Lyrics", value="their words"),
              "3": _node("PrimitiveFloat", "Maximum duration (seconds)", value=60),
              "4": _node("TextEncodeSong", caption=["1", 0], lyrics=["2", 0], duration=["3", 0]),
              "5": _node("EmptySongLatentAudio", seconds=["4", 1])}  # the real length comes back from the encoder: leave it linked
    p = W.find_params(_flat(prompt), {"TextEncodeSong": text})
    assert {k: p[k].targets for k in ("prompt", "lyrics", "duration")} == {"prompt": [("1", "value")], "lyrics": [("2", "value")], "duration": [("3", "value")]}
    prompt = {"4": _node("TextEncodeAceStepAudio", tags="theirs", lyrics="their words"), "5": _node("EmptyAceStepLatentAudio", seconds=120)}
    p = W.find_params(_flat(prompt), {"TextEncodeAceStepAudio": old})
    assert p["prompt"].targets == [("4", "tags")] and p["lyrics"].targets == [("4", "lyrics")] and p["duration"].targets == [("5", "seconds")]


def test_no_lyrics_means_instrumental_not_the_examples_lyrics():
    from types import SimpleNamespace
    from prism import generate
    prompt = {"4": _node("TextEncodeAceStepAudio", tags="theirs", lyrics="their words")}
    p = {"prompt": W.ParamInfo(targets=[("4", "tags")]), "lyrics": W.ParamInfo(targets=[("4", "lyrics")])}
    v = generate.Generator._values(SimpleNamespace(), None, {"kind": "audio"}, SimpleNamespace(prompt=prompt), p, {"prompt": "calm piano"})
    assert W.apply_params(prompt, p, v)["4"]["inputs"] == {"tags": "calm piano", "lyrics": ""}


def test_sound_and_3d_are_found_whatever_comfyui_calls_them(tmp_path, monkeypatch):
    names = [("Audio", "audio", "a1"), ("Music & SFX", "audio", "a2"), ("3D & Textures", "3d", "m1"), ("LLM", "llm", "no")]
    (tmp_path / "index.json").write_text(json.dumps([{"title": t, "type": k, "templates": [{"name": n}]} for t, k, n in names]), encoding="utf-8")
    for _t, _k, n in names:
        (tmp_path / f"{n}.json").write_text('{"nodes": [], "links": []}', encoding="utf-8")
    monkeypatch.setattr(catalog, "templates_dir", lambda: tmp_path)
    monkeypatch.setattr(config, "get", lambda k, d=None: str(tmp_path) if k == "comfy_dir" else d)
    c = catalog.Catalog()
    c.build({})
    assert {"a1", "a2", "m1"} <= set(c.entries) and "no" not in c.entries


def test_upscaling_stays_within_what_the_card_can_do(tmp_path):
    from PIL import Image
    from prism.generate import _upscale
    def size(w, h, scale):
        p = tmp_path / "p.png"
        Image.new("L", (w, h)).save(p)
        return _upscale(p, scale, True)
    assert size(400, 300, 4) == {"scale": 4.0, "tiling": False}
    assert size(1024, 768, 4) == {"scale": 4.0, "tiling": True}
    assert size(1024, 768, 2) == {"scale": 2.0, "tiling": False}
    assert size(4000, 3000, 4)["scale"] == 2.0 and size(6000, 6000, 4)["scale"] == 1.0
    assert size(400, 300, None)["scale"] == 4.0 and size(400, 300, "1; rm")["scale"] == 4.0


def test_a_picture_thats_only_previewed_gets_saved():
    prompt = {"1": _node("PreviewImage", images=["2", 0]), "2": _node("RemoveBackground"), "3": _node("MaskPreview", mask=["2", 1])}
    W._substitute_frontend_nodes(prompt)
    assert prompt["1"]["class_type"] == "SaveImage" and prompt["1"]["inputs"]["images"] == ["2", 0] and prompt["3"]["class_type"] == "MaskPreview"
    prompt = {"1": _node("PreviewImage", images=["2", 0]), "2": _node("X"), "3": _node("SaveImage", images=["2", 0], filename_prefix="a")}
    W._substitute_frontend_nodes(prompt)
    assert prompt["1"]["class_type"] == "PreviewImage"  # a step on the way to the saved picture
