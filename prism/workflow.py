"""Turn ComfyUI UI-format workflows (what templates and the editor save) into API prompts.

The ComfyUI editor saves graphs with subgraphs, reroutes, bypassed nodes and positional
widget values. The /prompt endpoint wants a flat {id: {class_type, inputs}} dict. This
module does that conversion using the server's /object_info for input names, then finds
the handful of things a person actually wants to change (prompt, size, seed, steps,
duration, input image) so a template can be driven like a simple form.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from typing import Any

FRONTEND_ONLY = {"Note", "MarkdownNote", "Reroute", "PrimitiveNode", "Label (rgthree)", "Fast Groups Bypasser (rgthree)"}
WIDGET_TYPES = {"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO", "COMFY_DYNAMICCOMBO_V3"}
CONTROL_WORDS = {"fixed", "increment", "decrement", "randomize"}
SUBGRAPH_IN = -10
SUBGRAPH_OUT = -20


class ConvertError(Exception):
    pass


# ---------------------------------------------------------------- helpers


def _links_map(links) -> dict[int, tuple]:
    out = {}
    for lk in links or []:
        if isinstance(lk, dict):
            out[lk["id"]] = (lk["origin_id"], lk["origin_slot"], lk["target_id"], lk["target_slot"], lk.get("type"))
        elif isinstance(lk, (list, tuple)) and len(lk) >= 5:
            out[lk[0]] = (lk[1], lk[2], lk[3], lk[4], lk[5] if len(lk) > 5 else None)
    return out


def _opts(spec) -> dict:
    return spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}


def _is_widget(spec) -> bool:
    t = spec[0]
    opts = _opts(spec)
    if opts.get("forceInput") or opts.get("rawLink"):
        return False
    return isinstance(t, list) or t in WIDGET_TYPES or "socketless" in opts


def _normal_spec(spec):
    """An input that accepts several types ("FLOAT,INT") has a widget when it names one with
    widgetType, as the ComfyUI frontend does; otherwise it is only a socket. Without this, such a
    widget is skipped and every saved value after it lands one slot early (LTX's audio frame rate
    became its batch size)."""
    t = spec[0] if spec else None
    if isinstance(t, str) and "," in t:
        wt = _opts(spec).get("widgetType")
        if wt in WIDGET_TYPES:
            return [wt, *spec[1:]]
    return spec


def _input_specs(info: dict) -> list[tuple[str, list, bool]]:
    """Inputs of a node type in canonical order: (name, spec, required)."""
    inp = info.get("input", {})
    order = info.get("input_order") or {k: list(v.keys()) for k, v in inp.items()}
    out = []
    for sec in ("required", "optional"):
        for name in order.get(sec, []):
            spec = inp.get(sec, {}).get(name)
            if spec is not None:
                out.append((name, _normal_spec(spec), sec == "required"))
    return out


def _combo_options(spec) -> list | None:
    t = spec[0]
    if isinstance(t, list):
        return t
    if t == "COMBO":
        return _opts(spec).get("options", [])
    return None


def _map_widgets(info: dict, values) -> dict[str, Any]:
    """Assign positional widgets_values to input names."""
    if isinstance(values, dict):
        return {k: v for k, v in values.items() if not isinstance(v, dict)}
    values = list(values or [])
    out: dict[str, Any] = {}
    pos = 0

    def default_of(spec):
        o = _opts(spec)
        if "default" in o:
            return o["default"]
        opts = _combo_options(spec)
        if opts:
            return opts[0]
        if spec[0] == "COMFY_DYNAMICCOMBO_V3" and o.get("options"):
            return o["options"][0].get("key")
        return None

    def take(specs, prefix=""):
        nonlocal pos
        for name, spec, _req in specs:
            if not _is_widget(spec):
                continue
            if pos >= len(values):
                d = default_of(spec)
                if d is not None:
                    out[prefix + name] = d
                v = d
            else:
                v = values[pos]
                if not _fits(spec, v) and _fits(spec, default_of(spec)):
                    # a widget added after this workflow was saved: keep the value for the next input
                    v = default_of(spec)
                    out[prefix + name] = v
                else:
                    pos += 1
                    out[prefix + name] = v
                    t = spec[0]
                    if t in ("INT", "FLOAT") and pos < len(values) and isinstance(values[pos], str) and values[pos] in CONTROL_WORDS:
                        pos += 1  # control_after_generate widget
                    elif isinstance(t, list) or t == "COMBO":
                        o = _opts(spec)
                        if o.get("image_upload") or o.get("video_upload") or o.get("audio_upload"):
                            if pos < len(values) and isinstance(values[pos], (str, type(None))) and values[pos] in ("image", "video", "audio", "", None):
                                pos += 1  # the upload button widget
            t = spec[0]
            if t == "COMFY_DYNAMICCOMBO_V3":
                for opt in _opts(spec).get("options", []):
                    if opt.get("key") == v:
                        nested = []
                        for sec in ("required", "optional"):
                            for n2, s2 in (opt.get("inputs", {}).get(sec) or {}).items():
                                nested.append((n2, s2, sec == "required"))
                        take(nested, prefix + name + ".")
                        break

    take(_input_specs(info))
    return out


MODEL_EXTS = (".safetensors", ".gguf", ".ckpt", ".pt", ".pth", ".bin", ".sft", ".onnx", ".json", ".yaml", ".png", ".jpg", ".jpeg", ".webp", ".mp4", ".wav", ".mp3")


def _fits(spec, v) -> bool:
    """Stricter than _check_value: used to detect positional misalignment."""
    if v is None:
        return False
    if not _check_value(spec, v):
        return False
    opts = _combo_options(spec)
    if opts:
        if v in opts:
            return True
        # model/file names may simply not be installed yet
        return isinstance(v, str) and v.lower().endswith(MODEL_EXTS)
    if spec[0] == "COMFY_DYNAMICCOMBO_V3":
        return any(o.get("key") == v for o in _opts(spec).get("options", []))
    if spec[0] in ("INT", "FLOAT"):
        o = _opts(spec)
        if "min" in o and v < o["min"] - 1e-9:
            return False
        if "max" in o and v > o["max"] + 1e-9:
            return False
    return True


def _check_value(spec, v) -> bool:
    t = spec[0]
    if isinstance(t, list) or t == "COMBO":
        return isinstance(v, (str, int, float))
    if t == "INT":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "FLOAT":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "BOOLEAN":
        return isinstance(v, bool)
    if t == "STRING":
        return isinstance(v, str)
    if t == "COMFY_DYNAMICCOMBO_V3":
        return isinstance(v, str)
    return True


def _find_spec(info, dotted: str, values: dict | None = None):
    """Spec for a (possibly dynamic-combo nested 'a.b') input name. `values` (the node's
    inputs) picks the selected option at each level; without it the first match is used."""
    parts = dotted.split(".")
    specs = {n: s for n, s, _ in _input_specs(info)}
    spec = specs.get(parts[0])
    for i, p in enumerate(parts[1:], 1):
        if spec is None or spec[0] != "COMFY_DYNAMICCOMBO_V3":
            return None
        selected = (values or {}).get(".".join(parts[:i]))
        found = None
        for opt in _opts(spec).get("options", []):
            if selected is not None and opt.get("key") != selected:
                continue
            for sec in ("required", "optional"):
                s2 = (opt.get("inputs", {}).get(sec) or {}).get(p)
                if s2 is not None and found is None:
                    found = s2
        spec = found
    return spec


# ---------------------------------------------------------------- flattening


@dataclass
class Level:
    prefix: str  # "" or "57:" or "57:12:"
    nodes: dict  # ui id -> ui node
    links: dict  # link id -> tuple
    sg: dict | None  # subgraph definition (None at top)
    parent: "Level | None"
    outer_node: dict | None  # the subgraph node in the parent level


@dataclass
class Flat:
    prompt: dict
    ui_nodes: dict  # flat id -> ui node dict (for properties/title)
    boundary: dict  # (outer flat id, sg input name/label) -> [(flat id, input name)]
    sg_inputs: dict  # outer flat id -> list of {name, label, type}
    bypassed_images: list  # flat ids of LoadImage-like nodes that are bypassed/muted
    warnings: list = field(default_factory=list)


class Converter:
    def __init__(self, workflow: dict, object_info: dict, enable: set[str] | None = None):
        self.wf = workflow
        self.oi = object_info
        self.enable = set(enable or ())
        self.subgraphs = {sg["id"]: sg for sg in (workflow.get("definitions") or {}).get("subgraphs", [])}
        self.prompt: dict[str, dict] = {}
        self.ui_nodes: dict[str, dict] = {}
        self.boundary: dict[tuple, list] = {}
        self.sg_inputs: dict[str, list] = {}
        self.bypassed_images: list[str] = []
        self.warnings: list[str] = []
        self._depth = 0

    # -- modes
    def mode(self, level: Level, node: dict) -> int:
        fid = level.prefix + str(node["id"])
        if fid in self.enable:
            return 0
        return node.get("mode", 0) or 0

    # -- resolution of a node output to an API reference
    def resolve_output(self, level: Level, node_id, slot: int, trace: list):
        self._depth += 1
        if self._depth > 400:
            raise ConvertError("graph too deep or cyclic")
        try:
            node = level.nodes.get(node_id)
            if node is None:
                return None
            t = node["type"]
            m = self.mode(level, node)
            if m == 2:
                return None
            if t == "Reroute":
                return self.resolve_input(level, node, 0, trace)
            if t == "PrimitiveNode":
                wv = node.get("widgets_values") or []
                return ("value", wv[0]) if wv else None
            if m == 4:
                outs = node.get("outputs") or []
                otype = outs[slot]["type"] if slot < len(outs) else None
                ins = node.get("inputs") or []
                order = [slot] + [i for i in range(len(ins)) if i != slot]
                for i in order:
                    if i < len(ins) and ins[i].get("link") is not None and (otype is None or ins[i].get("type") == otype or otype == "*"):
                        r = self.resolve_input(level, node, i, trace)
                        if r is not None:
                            return r
                return None
            if t in self.subgraphs:
                sg = self.subgraphs[t]
                inner = self._enter(level, node)
                outs = sg.get("outputs") or []
                if slot >= len(outs):
                    return None
                for lid in outs[slot].get("linkIds") or []:
                    lk = inner.links.get(lid)
                    if lk and lk[2] == SUBGRAPH_OUT:
                        return self.resolve_output(inner, lk[0], lk[1], trace)
                return None
            if t in self.oi:
                return ("node", level.prefix + str(node_id), slot)
            return None
        finally:
            self._depth -= 1

    def resolve_input(self, level: Level, node: dict, idx: int, trace: list):
        ins = node.get("inputs") or []
        if idx >= len(ins):
            return None
        lid = ins[idx].get("link")
        if lid is None:
            return None
        lk = level.links.get(lid)
        if lk is None:
            return None
        origin_id, origin_slot = lk[0], lk[1]
        if origin_id == SUBGRAPH_IN:
            sg = level.sg
            sg_in = (sg.get("inputs") or [])[origin_slot] if origin_slot < len(sg.get("inputs") or []) else None
            if sg_in is None:
                return None
            outer = level.outer_node
            outer_fid = level.parent.prefix + str(outer["id"])
            trace.append((outer_fid, sg_in["name"]))
            # find the outer input with this name
            o_ins = outer.get("inputs") or []
            for j, oi_ in enumerate(o_ins):
                if oi_.get("name") == sg_in["name"]:
                    if oi_.get("link") is not None:
                        return self.resolve_input(level.parent, outer, j, trace)
                    break
            # values the person set on the subgraph node, one per widget-typed subgraph input
            wv = outer.get("widgets_values")
            if isinstance(wv, list) and wv:
                widget_inputs = [x for x in (sg.get("inputs") or []) if x.get("type") in WIDGET_TYPES]
                k = 0
                for x in widget_inputs:
                    if k >= len(wv):
                        break
                    if x.get("name") == sg_in["name"]:
                        return ("value", wv[k])
                    k += 1
                    if x.get("type") == "INT" and k < len(wv) and isinstance(wv[k], str) and wv[k] in CONTROL_WORDS:
                        k += 1
            return None
        return self.resolve_output(level, origin_id, origin_slot, trace)

    def _enter(self, level: Level, node: dict) -> Level:
        sg = self.subgraphs[node["type"]]
        return Level(
            prefix=level.prefix + str(node["id"]) + ":",
            nodes={n["id"]: n for n in sg.get("nodes", [])},
            links=_links_map(sg.get("links")),
            sg=sg,
            parent=level,
            outer_node=node,
        )

    # -- emit API nodes
    def emit_level(self, level: Level):
        for node in level.nodes.values():
            t = node["type"]
            fid = level.prefix + str(node["id"])
            m = self.mode(level, node)
            if t in ("LoadImage", "LoadImageMask", "LoadVideo", "LoadAudio") and m in (2, 4):
                self.bypassed_images.append(fid)
            if m in (2, 4) or t in FRONTEND_ONLY:
                continue
            if t in self.subgraphs:
                inner = self._enter(level, node)
                self.sg_inputs[fid] = [
                    {"name": i["name"], "label": i.get("label") or i.get("localized_name") or i["name"], "type": i.get("type")}
                    for i in (inner.sg.get("inputs") or [])
                ]
                self.emit_level(inner)
                continue
            info = self.oi.get(t)
            if info is None:
                raise ConvertError(f"node type '{t}' is not installed in ComfyUI")
            widgets = _map_widgets(info, node.get("widgets_values"))
            inputs: dict[str, Any] = {}
            ui_inputs = node.get("inputs") or []
            linked_names = set()
            for idx, ui_in in enumerate(ui_inputs):
                if ui_in.get("link") is None:
                    continue
                name = ui_in.get("name")
                trace: list = []
                r = self.resolve_input(level, node, idx, trace)
                for b in trace:
                    self.boundary.setdefault(b, []).append((fid, name))
                if r is None:
                    continue
                linked_names.add(name)
                if r[0] == "node":
                    inputs[name] = [r[1], r[2]]
                else:
                    inputs[name] = r[1]
            for name, v in widgets.items():
                if name not in linked_names and name not in inputs:
                    inputs[name] = v
            self.prompt[fid] = {"class_type": t, "inputs": inputs, "_meta": {"title": node.get("title") or info.get("display_name") or t}}
            self.ui_nodes[fid] = node

    def _fix_stale_options(self, prompt: dict):
        """Options renamed or removed since the workflow was saved fall back to the node's default,
        which is what the ComfyUI editor would offer. Model file names are left alone (they may
        simply not be downloaded yet)."""
        for fid, node in prompt.items():
            info = self.oi.get(node["class_type"], {})
            for name, v in list(node["inputs"].items()):
                if isinstance(v, list):
                    continue
                spec = _find_spec(info, name, node["inputs"])
                if spec is None:
                    continue
                opts = _combo_options(spec)
                if not opts or v in opts:
                    continue
                if isinstance(v, str) and v.lower().endswith(MODEL_EXTS):
                    continue
                d = _opts(spec).get("default", opts[0])
                node["inputs"][name] = d
                self.warnings.append(f"{node['class_type']}.{name}: '{v}' is no longer an option, using '{d}'")

    def run(self) -> Flat:
        top = Level(prefix="", nodes={n["id"]: n for n in self.wf.get("nodes", [])}, links=_links_map(self.wf.get("links")), sg=None, parent=None, outer_node=None)
        self.emit_level(top)
        # prune to ancestors of the nodes that save files (previews only when nothing saves)
        outputs = [fid for fid, n in self.prompt.items() if self.oi.get(n["class_type"], {}).get("output_node")]
        savers = [fid for fid in outputs if self.prompt[fid]["class_type"].startswith("Save")]
        if savers:
            outputs = savers
        else:  # drop previews that lost their input (e.g. fed by a bypassed node)
            def complete(fid):
                info = self.oi.get(self.prompt[fid]["class_type"], {})
                return all(name in self.prompt[fid]["inputs"] or not req or _is_widget(spec)
                           for name, spec, req in _input_specs(info))
            outputs = [fid for fid in outputs if complete(fid)]
        keep: set[str] = set()
        stack = list(outputs)
        while stack:
            fid = stack.pop()
            if fid in keep or fid not in self.prompt:
                continue
            keep.add(fid)
            for v in self.prompt[fid]["inputs"].values():
                if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
                    stack.append(v[0])
        prompt = {k: v for k, v in self.prompt.items() if k in keep}
        self._fix_stale_options(prompt)
        _substitute_frontend_nodes(prompt)
        return Flat(prompt=prompt, ui_nodes={k: v for k, v in self.ui_nodes.items()}, boundary=self.boundary,
                    sg_inputs=self.sg_inputs, bypassed_images=self.bypassed_images, warnings=self.warnings)


def resolve_switches(prompt: dict, object_info: dict, keep_ids: set | frozenset = frozenset()) -> dict:
    """Wire past if/else switches whose condition is fixed, then drop what no output needs.
    `keep_ids`: switches and yes/no boxes Prism offers as settings (Turbo), which can still change.

    For a template entry that pins a switch (TRELLIS.2 vs Pixal3D): the other branch's loaders would
    still be checked by ComfyUI, so its model files would have to be downloaded for nothing.
    """
    prompt = copy.deepcopy(prompt)

    def fixed(v):
        if isinstance(v, bool):
            return v
        if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
            n = prompt.get(v[0]) or {}
            if n.get("class_type") == "PrimitiveBoolean" and isinstance(n["inputs"].get("value"), bool):
                return n["inputs"]["value"]
        return None

    changed = True
    while changed:
        changed = False
        for fid, n in list(prompt.items()):
            if n["class_type"] != "ComfySwitchNode" or fid in keep_ids:
                continue
            by = n["inputs"].get("switch")
            if isinstance(by, list) and by and by[0] in keep_ids:
                continue
            cond = fixed(by)
            if cond is None:
                continue
            chosen = n["inputs"].get("on_true" if cond else "on_false")
            for m in prompt.values():
                for k, v in m["inputs"].items():
                    if isinstance(v, list) and len(v) == 2 and v[0] == fid:
                        m["inputs"][k] = chosen
            del prompt[fid]
            changed = True
    # keep only what leads to an output node
    keep, stack = set(), [fid for fid, n in prompt.items() if (object_info.get(n["class_type"]) or {}).get("output_node")]
    while stack:
        fid = stack.pop()
        if fid in keep or fid not in prompt:
            continue
        keep.add(fid)
        stack.extend(v[0] for v in prompt[fid]["inputs"].values() if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str))
    return {fid: n for fid, n in prompt.items() if fid in keep}


def _is_link(v, prompt: dict) -> bool:
    return isinstance(v, list) and len(v) == 2 and isinstance(v[0], str) and v[0] in prompt and isinstance(v[1], int)


def _substitute_frontend_nodes(prompt: dict) -> None:
    """Swap nodes that need the editor's live viewport for plain ones that do the same job.

    Save3DAdvanced takes a `viewport_state` that only the ComfyUI editor's 3D view can fill in;
    SaveGLB saves the same model file without one.
    """
    used = {v[0] for n in prompt.values() for v in n["inputs"].values() if _is_link(v, prompt)}
    if not any(n["class_type"].startswith("Save") for n in prompt.values()):  # only shown, never saved (BiRefNet)
        for n in prompt.values():
            if n["class_type"] == "PreviewImage" and "images" in n["inputs"]:
                n["class_type"] = "SaveImage"
                n["inputs"] = {"images": n["inputs"]["images"], "filename_prefix": "ComfyUI"}
    for fid, n in prompt.items():
        if n["class_type"] == "Save3DAdvanced" and fid not in used:
            ins = n["inputs"]
            n["class_type"] = "SaveGLB"
            n["inputs"] = {"mesh": ins.get("model_3d"), "filename_prefix": ins.get("filename_prefix") or "3d/ComfyUI"}
            n.setdefault("_meta", {})["title"] = "Save GLB"
        if n["class_type"] == "CreateBoundingBoxes":
            # boxes drawn in the editor on the template's own example picture ("dress", at 128,192): wrong for any other
            for nm in ("editor_state", "last_incoming"):
                if isinstance(n["inputs"].get(nm), list) and not _is_link(n["inputs"][nm], prompt):
                    n["inputs"][nm] = []
        for nm, v in n["inputs"].items():
            if isinstance(v, list) and not _is_link(v, prompt):
                n["inputs"][nm] = {"__value__": v}  # ComfyUI reads a bare list as a link to another node


def _older_text_generate(workflow: dict, object_info: dict) -> dict:
    """Run templates made for TextGenerateV2 on a ComfyUI that only has TextGenerate.

    The two do the same thing. V2 takes lists of pictures, videos and sounds (`images.image1`…) where the
    older node takes one of each, and stores presence_penalty before the seed instead of after it.
    """
    if "TextGenerateV2" in object_info or "TextGenerate" not in object_info or "TextGenerateV2" not in json.dumps(workflow):
        return workflow
    wf = copy.deepcopy(workflow)
    names = {"images.image1": "image", "videos.video1": "video", "audios.audio1": "audio"}
    for level in [wf, *((wf.get("definitions") or {}).get("subgraphs") or [])]:
        for n in level.get("nodes", []):
            if n.get("type") != "TextGenerateV2":
                continue
            extra = [i["name"] for i in n.get("inputs", []) if i.get("link") and "." in i["name"] and i["name"].split(".")[0] in ("images", "videos", "audios")
                     and i["name"] not in names]
            if extra:  # more than one picture: the older node really can't do it
                continue
            n["type"] = "TextGenerate"
            for i in n.get("inputs", []):
                i["name"] = names.get(i["name"], i["name"])
            w = n.get("widgets_values")
            if isinstance(w, list) and len(w) == 13 and w[2] == "on":
                w[8], w[9] = w[9], w[8]
    return wf


def convert(workflow: dict, object_info: dict, enable: set[str] | None = None) -> Flat:
    return Converter(_older_text_generate(workflow, object_info), object_info, enable).run()


# ---------------------------------------------------------------- validation


def validate(prompt: dict, object_info: dict, ignore_missing_models: bool = True) -> list[str]:
    """Structural checks similar to ComfyUI's own. Returns a list of problems."""
    problems = []
    for fid, node in prompt.items():
        info = object_info.get(node["class_type"])
        if info is None:
            problems.append(f"{fid}: unknown node {node['class_type']}")
            continue
        specs = {n: (s, req) for n, s, req in _input_specs(info)}
        for name, (spec, req) in specs.items():
            if name not in node["inputs"]:
                opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
                if not req or opts.get("lazy") or spec[0] in ("COMFY_AUTOGROW_V3", "COMFY_DYNAMICGROUP_V3"):
                    continue
                problems.append(f"{fid} {node['class_type']}: missing required input '{name}'")
        for name, v in node["inputs"].items():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
                src = prompt.get(v[0])
                if src is None:
                    problems.append(f"{fid}: input '{name}' links to missing node {v[0]}")
                    continue
                souts = object_info.get(src["class_type"], {}).get("output", [])
                if v[1] >= len(souts):
                    problems.append(f"{fid}: input '{name}' uses output {v[1]} of {src['class_type']} which has {len(souts)}")
                continue
            spec = _find_spec(info, name, node["inputs"])
            if spec is None:
                continue
            if not _check_value(spec, v):
                problems.append(f"{fid} {node['class_type']}.{name}: bad value {v!r} for {spec[0] if isinstance(spec[0], str) else 'COMBO'}")
                continue
            opts = _combo_options(spec)
            if opts is not None and opts and v not in opts and not ignore_missing_models:
                problems.append(f"{fid} {node['class_type']}.{name}: '{v}' not available")
    return problems


# ---------------------------------------------------------------- parameters

PARAM_SYNONYMS = {
    "prompt": {"prompt", "text", "positive", "positive_prompt", "prompt_text", "user_prompt", "user_input"},
    "negative_prompt": {"negative_prompt", "negative", "negative_text"},
    "width": {"width"},
    "height": {"height"},
    "seed": {"seed", "noise_seed"},
    "steps": {"steps"},
    "cfg": {"cfg", "cfg_scale"},
    "length": {"length", "frames", "num_frames", "frame_count"},
    "fps": {"fps", "frame_rate"},
    # audio templates (Stable Audio 3): clip length in seconds, the kind of sound, Qwen prompt polish
    "duration": {"duration", "seconds_total", "audio_length"},
    "category": {"category", "reprompt_category", "audio_category"},
    "reprompt": {"use_reprompt", "enable_reprompt", "reprompt"},
}
IMAGE_LOADERS = {"LoadImage"}
# a yes/no switch for a template's fast path (Wan 2.2's "Enable Lightning LoRA", "enable_turbo_mode")
TURBO_RE = re.compile(r"turbo|lightning|lightx2v|distill|fast[ _-]?mode|\b[48][ _-]?steps?\b", re.I)


def _links_of(prompt):
    fwd: dict[str, list] = {}
    for fid, n in prompt.items():
        for name, v in n["inputs"].items():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
                fwd.setdefault(v[0], []).append((fid, name))
    return fwd


def _polarity(prompt, fwd, start: str) -> str | None:
    seen = {start}
    frontier = [start]
    for _ in range(10):
        nxt = []
        for fid in frontier:
            for dst, name in fwd.get(fid, []):
                if name in ("positive", "conditioning_positive", "cond", "positive_cond"):
                    return "positive"
                if name in ("negative", "conditioning_negative", "uncond", "negative_cond"):
                    return "negative"
                if dst not in seen:
                    seen.add(dst)
                    nxt.append(dst)
        frontier = nxt
    return None


@dataclass
class ParamInfo:
    targets: list  # [(flat id, input name)]
    default: Any = None


def _fed_by(prompt: dict, value, targets: set, depth: int = 8) -> bool:
    """Is this input a link whose upstream chain passes through one of `targets`?"""
    if depth <= 0 or not (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)):
        return False
    src = value[0]
    if src in targets:
        return True
    node = prompt.get(src)
    return bool(node) and any(_fed_by(prompt, v, targets, depth - 1) for v in node["inputs"].values())


def _literal(prompt: dict, value):
    """The number behind an input: the value itself, or a Primitive node it's wired to."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
        n = prompt.get(value[0]) or {}
        if n.get("class_type", "").startswith("Primitive"):
            v = n["inputs"].get("value")
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return v
    return None


def _switch_values(prompt: dict, value, turbo_ids: set) -> tuple:
    """(normal, turbo) values for an input fed by an if/else switch on a turbo toggle."""
    if not (isinstance(value, list) and len(value) == 2):
        return None, None
    n = prompt.get(value[0]) or {}
    if "Switch" not in n.get("class_type", ""):
        return None, None
    ins = n["inputs"]
    off, on = _literal(prompt, ins.get("on_false")), _literal(prompt, ins.get("on_true"))
    sw = ins.get("switch")
    if not (isinstance(sw, list) and sw[0] in turbo_ids):
        return (off if off is not None else on), None
    return off, on


def _match_synonym(names: set) -> str | None:
    """Which knob a set of input names/labels means; negative before positive ("negative_prompt" contains "prompt")."""
    order = ["negative_prompt"] + [k for k in PARAM_SYNONYMS if k != "negative_prompt"]
    return next((k for k in order if names & PARAM_SYNONYMS[k]), None)


def find_params(flat: Flat, object_info: dict) -> dict[str, ParamInfo]:
    prompt = flat.prompt
    params: dict[str, ParamInfo] = {}

    def add(key, fid, name):
        if fid not in prompt:
            return
        p = params.setdefault(key, ParamInfo(targets=[]))
        if (fid, name) not in p.targets:
            p.targets.append((fid, name))
            if p.default is None:
                v = prompt[fid]["inputs"].get(name)
                if not isinstance(v, list):
                    p.default = v

    # 1) named inputs of top-level subgraphs
    for (outer, sg_name), targets in flat.boundary.items():
        if ":" in outer:
            continue
        name_only = {sg_name.lower()}
        labels = set()
        is_bool = False
        for i in flat.sg_inputs.get(outer, []):
            if i["name"] == sg_name:
                labels.add(str(i["label"]).lower())
                is_bool = i.get("type") == "BOOLEAN"
        if is_bool and any(TURBO_RE.search(lb) for lb in labels | name_only):
            for fid, name in targets:
                add("turbo", fid, name)
            continue
        # The label the template's author gave the input says what it is; the internal name is often
        # generic. FLUX 3's negative prompt is named "text" but labelled "negative_prompt", and
        # matching the name first sent the user's prompt into the negative prompt too.
        key = _match_synonym(labels) or _match_synonym(name_only)
        if key:
            for fid, name in targets:
                add(key, fid, name)

    fwd = _links_of(prompt)
    # 2) prompts by tracing text encoders to sampler inputs
    if "prompt" not in params or "negative_prompt" not in params:
        for fid, n in prompt.items():
            info = object_info.get(n["class_type"], {})
            specs = {nm: s for nm, s, _ in _input_specs(info)}
            text_names = [nm for nm in ("text", "prompt") if nm in specs and specs[nm][0] == "STRING"]
            if not text_names or "Encode" not in n["class_type"]:
                continue
            if "negative_prompt" in specs and "prompt" in specs:
                if "prompt" not in params:
                    add("prompt", fid, "prompt")
                if "negative_prompt" not in params:
                    add("negative_prompt", fid, "negative_prompt")
                continue
            pol = _polarity(prompt, fwd, fid)
            key = "negative_prompt" if pol == "negative" else "prompt"
            if pol is None and "prompt" in params:
                continue
            if key in params and any(t[0] != fid for t in params[key].targets) and key == "prompt" and pol is None:
                continue
            add(key, fid, text_names[0])

    # A prompt enhancer sits between the words you type and the text encoder: your words go into its box
    # (Fibo 2.0's "User Prompt", FLUX 3's layout prompt), and the switch beside it turns the enhancer on or off.
    if "prompt" in params:
        boxes = {fid: "value" for fid, n in prompt.items() if n["class_type"].startswith("PrimitiveString") and isinstance(n["inputs"].get("value"), str)
                 and re.search(r"user[ _](prompt|input)", str((n.get("_meta") or {}).get("title", "")), re.I)}
        boxes |= {fid: "prompt" for fid, n in prompt.items() if n["class_type"] == "Flux3LayoutPrompt" and isinstance(n["inputs"].get("prompt"), str)}
        for fid, nm in params["prompt"].targets:
            src = [b for b in boxes if _fed_by(prompt, prompt[fid]["inputs"].get(nm), {b})]
            if src and fid not in boxes:
                params["prompt"] = ParamInfo(targets=[(b, boxes[b]) for b in src], default=prompt[src[0]]["inputs"][boxes[src[0]]])
                break
    # Song models take a description and lyrics (ACE Music, ACE-Step, YuE2), often typed into boxes of their own
    def typed(fid, name):
        v = prompt[fid]["inputs"].get(name)
        if not _is_link(v, prompt):
            return fid, name
        box = prompt[v[0]]
        return (v[0], "value") if box["class_type"].startswith("Primitive") and not isinstance(box["inputs"].get("value"), list) else None

    song = False
    for fid, n in prompt.items():
        specs = {nm: s for nm, s, _ in _input_specs(object_info.get(n["class_type"], {}))}
        about = next((nm for nm in ("caption", "tags") if nm in specs), None)
        if not about or "lyrics" not in specs:
            continue
        song = True
        for key, nm in (("prompt", about), ("lyrics", "lyrics"), ("duration", "duration")):
            at = typed(fid, nm) if nm in n["inputs"] else None
            if at:
                add(key, *at)
    if song:  # the empty track has a length of its own in some (ACE-Step), which has to match
        for fid, n in prompt.items():
            if "Empty" in n["class_type"] and "Audio" in n["class_type"] and "seconds" in n["inputs"]:
                at = typed(fid, "seconds")
                if at:
                    add("duration", *at)
    if "reprompt" not in params:
        for fid, n in prompt.items():
            if (n["class_type"] == "ComfySwitchNode" and isinstance(n["inputs"].get("switch"), bool)
                    and re.search(r"\bPE\b|enhance", str((n.get("_meta") or {}).get("title", "")))):
                add("reprompt", fid, "switch")

    # 3) numeric knobs anywhere in the graph
    for fid, n in prompt.items():
        info = object_info.get(n["class_type"], {})
        specs = {nm: s for nm, s, _ in _input_specs(info)}
        ins = n["inputs"]
        if "width" in specs and "height" in specs and specs["width"][0] == "INT":
            add("width", fid, "width")
            add("height", fid, "height")
        for nm in ("seed", "noise_seed"):
            if nm in specs and specs[nm][0] == "INT":
                add("seed", fid, nm)
        if "steps" in specs and specs["steps"][0] == "INT":
            add("steps", fid, "steps")
        if "cfg" in specs and specs["cfg"][0] == "FLOAT" and ("Sampler" in n["class_type"] or "Guider" in n["class_type"]):
            add("cfg", fid, "cfg")
        if "length" in specs and specs["length"][0] == "INT" and "width" in specs:
            add("length", fid, "length")
        if "frames_number" in specs and specs["frames_number"][0] == "INT":
            add("length", fid, "frames_number")  # an audio track that must match the video's length
        for nm in ("fps", "frame_rate"):
            if nm in specs and specs[nm][0] in ("FLOAT", "INT"):
                add("fps", fid, nm)
        # upscalers: how many times bigger, and working in tiles so a big result fits in memory
        if n["class_type"] == "PrimitiveFloat" and re.search(r"\(scale\)|upscale factor", str((n.get("_meta") or {}).get("title", "")), re.I):
            add("scale", fid, "value")
        if (n["class_type"] == "ComfySwitchNode" and isinstance(ins.get("switch"), bool)
                and re.search(r"\btiling\b", str((n.get("_meta") or {}).get("title", "")), re.I)):
            add("tiling", fid, "switch")
        if n["class_type"] in IMAGE_LOADERS:
            add("image", fid, "image")
        if n["class_type"] == "LoadVideo" and "file" in n["inputs"]:
            add("video", fid, "file")
        # 3D knobs (the TRELLIS Studio set): shape detail, face budget, texture size, UV unwrapping
        if n["class_type"] == "Trellis2UpsampleStage" and "target_resolution" in specs:
            add("detail", fid, "target_resolution")
        if n["class_type"] == "VAEDecodeHunyuan3D" and "octree_resolution" in specs:
            add("detail", fid, "octree_resolution")
        if "target_face_count" in specs and specs["target_face_count"][0] == "INT":
            add("faces", fid, "target_face_count")
        if n["class_type"] == "PrimitiveInt" and re.search(r"texture", str((n.get("_meta") or {}).get("title", "")), re.I):
            add("texture_size", fid, "value")
        if n["class_type"] == "UnwrapMesh" and "segmenter" in specs:
            add("uv_method", fid, "segmenter")
        if (n["class_type"] == "PrimitiveBoolean" and isinstance(ins.get("value"), bool)
                and TURBO_RE.search(str((n.get("_meta") or {}).get("title", "")))):
            add("turbo", fid, "value")

    # An input wired to something upstream that is itself a target of the same knob gets its value
    # from there, often transformed (LTX's first pass runs at width/2). Setting it directly would
    # undo that, so leave it to the link.
    for key, p in params.items():
        targets = {fid for fid, _ in p.targets}
        keep = [(fid, nm) for fid, nm in p.targets
                if not _fed_by(prompt, prompt[fid]["inputs"].get(nm), targets - {fid})]
        if keep:
            p.targets = keep

    # Steps/CFG chosen by a turbo switch (MiniMax H3: 20 steps, or 8 with its Lightning LoRA) have no
    # number of their own: show the normal value, and keep the turbo one as "<key>_turbo".
    turbo_ids = {fid for fid, _ in params["turbo"].targets} if "turbo" in params else set()
    for key in ("steps", "cfg"):
        p = params.get(key)
        if not p or isinstance(p.default, (int, float)):
            continue
        for fid, nm in p.targets:
            off, on = _switch_values(prompt, prompt[fid]["inputs"].get(nm), turbo_ids)
            if off is not None:
                p.default = off
                if on is not None:
                    params[key + "_turbo"] = ParamInfo(targets=[], default=on)
                break

    # A clip length worked out from a "Duration" setting (seconds × fps + 1) has no number to show:
    # read the duration so the length control can start from the template's own value.
    if "length" in params and not isinstance(params["length"].default, (int, float)):
        fps = params["fps"].default if "fps" in params else None
        dur = next((n["inputs"]["value"] for n in prompt.values()
                    if n["class_type"] in ("PrimitiveInt", "PrimitiveFloat")
                    and isinstance(n["inputs"].get("value"), (int, float)) and not isinstance(n["inputs"].get("value"), bool)
                    and re.search(r"duration|seconds", str((n.get("_meta") or {}).get("title", "")), re.I)), None)
        if dur and isinstance(fps, (int, float)) and fps > 0:
            params["length"].default = int(round(dur * fps)) + 1

    # size driven by a resolution picker node: start from a 1 MP square
    for k in ("width", "height"):
        if k in params and not isinstance(params[k].default, (int, float)):
            params[k].default = 1024

    # steps/cfg only make sense to change when there is one sampler and no split schedule
    split = any("start_at_step" in n["inputs"] or "end_at_step" in n["inputs"] for n in prompt.values())
    if "steps" in params:
        vals = {repr(prompt[f]["inputs"].get(nm)) for f, nm in params["steps"].targets}
        if split or len(vals) > 1:
            params.pop("steps")
    if "cfg" in params:
        vals = {repr(prompt[f]["inputs"].get(nm)) for f, nm in params["cfg"].targets}
        if len(vals) > 1:
            params.pop("cfg")
    # several pictures: a first frame before a last one, so one picture alone becomes the start
    if "image" in params and len(params["image"].targets) > 1:
        labels = image_labels(flat, params["image"].targets)
        rank = lambda lb: 0 if re.search(r"first|start|front|begin", lb or "", re.I) else 2 if re.search(r"last|end", lb or "", re.I) else 1  # noqa: E731
        order = sorted(range(len(labels)), key=lambda i: rank(labels[i]))
        params["image"].targets = [params["image"].targets[i] for i in order]
    return params


VIEW_WORDS = re.compile(r"\b(first|last|start|end|front|back|left|right|top|bottom|reference|style|subject|mask|face|pose)\b", re.I)


def image_labels(flat: Flat, targets: list) -> list[str | None]:
    """What each picture input is for: its node's title (\"Load First Frame\"), or the name of the input it feeds
    (a multi-view 3D model's \"front\", \"left\"…). None when nothing says."""
    prompt = flat.prompt
    fwd = _links_of(prompt)
    out = []
    for fid, _ in targets:
        title = str((prompt.get(fid, {}).get("_meta") or {}).get("title", ""))
        t = re.sub(r"^\s*load\s+", "", title, flags=re.I).strip()
        if t and t.lower() not in ("image", "loadimage", "load image"):
            out.append(t[:1].upper() + t[1:].lower())
            continue
        label, frontier, seen = None, [fid], {fid}
        for _ in range(4):
            nxt = []
            for f in frontier:
                for dst, name in fwd.get(f, []):
                    m = VIEW_WORDS.search(name.replace("_", " "))
                    if m and not label:
                        label = m.group(1).capitalize()
                    if dst not in seen:
                        seen.add(dst)
                        nxt.append(dst)
            if label:
                break
            frontier = nxt
        out.append(label)
    return out


def apply_params(prompt: dict, params: dict[str, ParamInfo], values: dict[str, Any]) -> dict:
    out = copy.deepcopy(prompt)
    for key, val in values.items():
        if val is None or key not in params:
            continue
        for fid, name in params[key].targets:
            if fid in out:
                cur = out[fid]["inputs"].get(name)
                if key == "fps" and isinstance(cur, int) and not isinstance(cur, bool):
                    out[fid]["inputs"][name] = int(round(val))
                else:
                    out[fid]["inputs"][name] = val
    return out


VIDEO_SOURCES = {"GetVideoComponents", "LoadVideo", "VHS_LoadVideo", "VHS_LoadVideoPath", "LoadVideoUpload"}


def vision_first_frames(prompt: dict) -> dict:
    """A picture encoder (CLIPVisionEncode) fed a video's frames encodes only the ones the model sees.

    ComfyUI hands the sampler only the first batch_size encodings (conditioning is trimmed to the
    batch), so with one video at a time every frame after the first is wasted work, and costly:
    SigLIP keeps all 27 layers of every frame in float32, about 16 GB for a 4 s clip, which runs a
    16 GB card out of memory (Capybara video edit encodes every frame of its input video)."""
    videos = {fid for fid, n in prompt.items() if n.get("class_type") in VIDEO_SOURCES}
    if not videos:
        return prompt
    batch = max([v for n in prompt.values() for k, v in n.get("inputs", {}).items()
                 if k == "batch_size" and isinstance(v, int) and not isinstance(v, bool)] or [1])
    for fid, n in list(prompt.items()):
        img = n.get("inputs", {}).get("image")
        if n.get("class_type") == "CLIPVisionEncode" and _fed_by(prompt, img, videos):
            nid = f"{fid}_frames"
            prompt[nid] = {"class_type": "ImageFromBatch", "inputs": {"image": img, "batch_index": 0, "length": max(1, batch)}}
            n["inputs"]["image"] = [nid, 0]
    return prompt


def model_requirements(flat: Flat) -> list[dict]:
    """Model files the converted graph loads, from template metadata."""
    seen = {}
    for fid, node in flat.ui_nodes.items():
        if fid not in flat.prompt:
            continue
        for m in (node.get("properties") or {}).get("models") or []:
            name = m.get("name")
            if not name:
                continue
            # only count it if the node actually loads this file
            vals = [v for v in flat.prompt[fid]["inputs"].values() if isinstance(v, str)]
            if name not in vals:
                continue
            seen[(m.get("directory"), name)] = {"name": name, "directory": m.get("directory"), "url": m.get("url")}
    return list(seen.values())


def model_inputs(flat: Flat, object_info: dict) -> list[tuple[str, str, str]]:
    """(flat id, input name, filename) for every loader combo that names a model file."""
    out = []
    exts = (".safetensors", ".gguf", ".ckpt", ".pt", ".pth", ".bin", ".sft", ".onnx")
    for fid, n in flat.prompt.items():
        for name, v in n["inputs"].items():
            if isinstance(v, str) and v.lower().endswith(exts):
                out.append((fid, name, v))
    return out


def output_kind(flat: Flat) -> str:
    kinds = set()
    for n in flat.prompt.values():
        t = n["class_type"]
        if t in ("SaveVideo", "SaveWEBM", "SaveAnimatedWEBP", "SaveAnimatedPNG", "VHS_VideoCombine"):
            kinds.add("video")
        elif t in ("SaveImage", "SaveImageAdvanced"):
            kinds.add("image")
        elif "Audio" in t and t.startswith("Save"):
            kinds.add("audio")
        elif t.startswith("Save") and "3D" in t or t in ("SaveGLB",):
            kinds.add("3d")
    if "video" in kinds:
        return "video"
    if "image" in kinds:
        return "image"
    return next(iter(kinds), "other")
