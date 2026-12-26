"""Hunyuan3D 2.0 for Prism: one picture in, a textured 3D model out. Run it with the hunyuan3d folder's own Python:

    .venv/bin/python hunyuan3d_make.py --home ../hunyuan3d --image in.png --output out.glb \
        [--turbo] [--detail 384] [--faces 40000] [--texture-size 2048] [--seed 0]

First the shape model makes the geometry, then the paint model draws six views of it and bakes them
into a texture. --turbo uses the distilled version of both. Progress goes to stdout as lines Prism reads:

    PROGRESS <0..1> <text>
    INFO took <s>s peak_vram <GB>GB faces <n>
    DONE <path>
"""

from __future__ import annotations

import argparse
import contextlib
import gc
import multiprocessing
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path


def say(*parts):
    print(*parts, flush=True)


def cut_out(path: Path):
    """The picture as RGBA with a see-through background; a picture that already has one is left alone."""
    from PIL import Image, ImageOps
    image = ImageOps.exif_transpose(Image.open(path)).convert("RGBA")
    if image.getchannel("A").getextrema()[0] > 200:
        from rembg import new_session, remove
        image = remove(image, session=new_session("u2net", providers=["CPUExecutionProvider"]), bgcolor=[255, 255, 255, 0])
    if image.getchannel("A").getextrema()[1] < 50:
        raise SystemExit("Error: couldn't find an object in this picture. Try one with a plain background.")
    return image


def find_nvrtc():
    """cuDNN looks for this library by name only, and PyTorch keeps it where the system doesn't look."""
    import ctypes
    import importlib.util
    spec = importlib.util.find_spec("nvidia")
    for base in (spec.submodule_search_locations or []) if spec else []:
        for lib in sorted(Path(base, "cuda_nvrtc", "lib").glob("libnvrtc*.so*")):
            try:
                ctypes.CDLL(str(lib), mode=ctypes.RTLD_GLOBAL)
            except OSError:
                pass


@contextlib.contextmanager
def no_random_start():
    """Models normally fill themselves with random numbers, only for the weights to replace them: 10+ s for nothing."""
    import torch
    from torch.nn import init
    names = [n for n in dir(init) if n.endswith("_") and not n.startswith("_") and callable(getattr(init, n))]
    old = {n: getattr(init, n) for n in names}
    normal = torch.Tensor.normal_
    try:
        for n in names:
            setattr(init, n, lambda tensor, *args, **kwargs: tensor)
        torch.Tensor.normal_ = lambda self, *args, **kwargs: self
        yield
    finally:
        for n, f in old.items():
            setattr(init, n, f)
        torch.Tensor.normal_ = normal


class NearSurface:
    """Tencent's volume decoder tries every point in the box (57 million at 384). This one tries a coarse grid,
    then only the points around the surface it found, twice as fine each time."""

    def __call__(self, latents, geo_decoder, bounds=1.01, num_chunks=20000, mc_level=0.0, octree_resolution=384, **_):
        import torch
        import torch.nn.functional as F
        size, sizes = octree_resolution, []
        while size > 160 and size % 2 == 0:
            sizes.append(size)
            size //= 2

        def values(index, cells):  # the model's value at these grid points
            out = []
            for part in index.split(num_chunks):
                xyz = part.to(torch.float32) * (2 * bounds / cells) - bounds
                out.append(geo_decoder(queries=xyz[None].to(latents.dtype), latents=latents)[0, :, 0].float())
            return torch.cat(out)

        axis = torch.arange(size + 1, device=latents.device)
        grid = values(torch.cartesian_prod(axis, axis, axis), size).view(size + 1, size + 1, size + 1)
        for cells in reversed(sizes):
            inside = (grid > mc_level).float()[None, None]
            edge = (F.max_pool3d(inside, 3, 1, 1) != -F.max_pool3d(-inside, 3, 1, 1)) | (grid.abs() < 0.95)[None, None]
            edge = F.max_pool3d(edge.float(), 3, 1, 1)
            # everywhere else is plainly inside or outside: carry the coarse value over
            grid = F.interpolate(grid[None, None], size=(cells + 1,) * 3, mode="trilinear", align_corners=True)[0, 0]
            near = F.interpolate(edge, size=(cells + 1,) * 3, mode="trilinear", align_corners=True)[0, 0] > 0
            index = near.nonzero()
            grid[near] = values(index, cells)
        return grid[None]


def tidy(mesh, faces: int):
    """Drop loose crumbs and reduce the face count (Tencent's own steps, without a trip through the disk for each)."""
    import pymeshlab
    import trimesh
    from hy3dgen.shapegen.postprocessors import reduce_face, remove_floater
    ms = pymeshlab.MeshSet()
    ms.add_mesh(pymeshlab.Mesh(vertex_matrix=mesh.vertices, face_matrix=mesh.faces))
    ms = reduce_face(remove_floater(ms), max_facenum=faces)
    m = ms.current_mesh()
    return trimesh.Trimesh(m.vertex_matrix(), m.face_matrix())


def unwrap(vertices, faces):
    """Lay the surface out flat for the texture. Runs in its own process, while the paint models load."""
    import xatlas
    return xatlas.parametrize(vertices, faces)


def count_steps(pipe, start: float, end: float, text: str):
    """Report each denoising step of a diffusers pipeline."""
    step, seen = pipe.scheduler.step, {"n": 0}

    def counted(*args, **kwargs):
        seen["n"] += 1
        total = max(seen["n"], len(pipe.scheduler.timesteps))
        say(f"PROGRESS {start + (end - start) * seen['n'] / total:.3f} {text} · step {seen['n']}/{total}")
        return step(*args, **kwargs)

    pipe.scheduler.step = counted


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", type=Path, required=True, help="the folder with hy3dgen and weights")
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--turbo", action="store_true")
    ap.add_argument("--detail", type=int, default=384)
    ap.add_argument("--faces", type=int, default=40000)
    ap.add_argument("--texture-size", type=int, default=2048)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()

    say("PROGRESS 0.01 Preparing the picture")
    os.environ["HY3DGEN_MODELS"] = str(a.home / "weights")
    sys.path.insert(0, str(a.home))
    t0 = time.time()
    image = cut_out(a.image)
    find_nvrtc()

    import numpy as np
    import torch
    import trimesh
    from hy3dgen.shapegen import Hunyuan3DDiTFlowMatchingPipeline

    repo, kind = "tencent/Hunyuan3D-2", "-turbo" if a.turbo else ""
    say("PROGRESS 0.04 Loading the shape model")
    with no_random_start():
        shape = Hunyuan3DDiTFlowMatchingPipeline.from_pretrained(repo, subfolder=f"hunyuan3d-dit-v2-0{kind}", variant="fp16")
        if a.turbo:
            shape.enable_flashvdm()
        else:
            shape.vae.volume_decoder = NearSurface()
    steps = 5 if a.turbo else 50
    say("PROGRESS 0.1 Shaping")
    with torch.inference_mode():
        mesh = shape(image=image, num_inference_steps=steps, octree_resolution=a.detail,
                     num_chunks=200000 if a.turbo else 20000, generator=torch.manual_seed(a.seed), enable_pbar=False,
                     callback=lambda i, t, out: say(f"PROGRESS {0.1 + 0.25 * (i + 1) / steps:.3f} "
                                                    + (f"Shaping · step {i + 1}/{steps}" if i + 1 < steps else "Building the surface")),
                     callback_steps=1)[0]
    if mesh is None:
        raise SystemExit("Error: no shape came out of this picture. Try another seed or a clearer picture.")
    del shape
    gc.collect()
    torch.cuda.empty_cache()
    say(f"PROGRESS 0.45 Cleaning up {len(mesh.faces):,} faces")
    mesh = tidy(mesh, a.faces)
    shape_done = time.time()

    say("PROGRESS 0.5 Loading the paint model")
    helper = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"))
    layout = helper.submit(unwrap, np.array(mesh.vertices), np.array(mesh.faces))
    from hy3dgen.texgen import Hunyuan3DPaintPipeline, pipelines as tex

    normals = {}

    def laid_out(m):  # as Tencent's, but the smooth shading survives the cuts the layout makes
        vmap, faces, uvs = layout.result()
        normals["n"] = m.vertex_normals[vmap]
        return trimesh.Trimesh(m.vertices[vmap], faces, process=False, visual=trimesh.visual.TextureVisuals(uv=uvs))

    tex.mesh_uv_wrap = laid_out
    paint = Hunyuan3DPaintPipeline.from_pretrained(str(a.home / "weights" / repo), subfolder=f"hunyuan3d-paint-v2-0{kind}")
    paint.config.texture_size = a.texture_size
    paint.render.set_default_texture_resolution(a.texture_size)
    light = paint.models["delight_model"]

    def light_once(picture):  # it's done after one picture: hand its memory to the painter
        done = light(picture)
        light.pipeline.to("cpu")
        torch.cuda.empty_cache()
        say("PROGRESS 0.66 Painting")
        return done

    count_steps(light.pipeline, 0.55, 0.65, "Evening out the light")
    count_steps(paint.models["multiview_model"].pipeline, 0.68, 0.92, "Painting")
    paint.models["delight_model"] = light_once
    say("PROGRESS 0.55 Evening out the light")
    mesh = paint(mesh, image)

    say("PROGRESS 0.95 Saving")
    # glTF counts a material with no metal setting as solid metal, which looks nearly black: say it isn't
    picture = mesh.visual.material.image.convert("RGB")
    mesh.visual = trimesh.visual.TextureVisuals(uv=mesh.visual.uv, material=trimesh.visual.material.PBRMaterial(
        baseColorTexture=picture, metallicFactor=0.0, roughnessFactor=0.8))
    mesh.vertex_normals = normals["n"]
    a.output.parent.mkdir(parents=True, exist_ok=True)
    mesh.export(str(a.output), include_normals=True)
    peak = torch.cuda.max_memory_reserved() / 2**30
    say(f"INFO took {time.time() - t0:.0f}s shape {shape_done - t0:.0f}s peak_vram {peak:.1f}GB faces {len(mesh.faces)}")
    say("DONE", a.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
