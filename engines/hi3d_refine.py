"""Hi3D 1.0 geometry refinement for Prism. Run it with the hi3d folder's own Python:

    .venv/bin/python hi3d_refine.py --image in.png --coarse-mesh coarse.glb --output out.glb \
        [--resolution 1024] [--steps 25] [--seed 0] [--offload] [--remove-background]

Hi3D sharpens a rough 3D model into high-detail geometry, guided by a picture of the same object.
It makes shape only: no colours or textures. Progress goes to stdout as lines Prism reads:

    PROGRESS <0..1> <text>
    DONE <path>
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path


def say(*parts):
    print(*parts, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="hi3d-official/Hi3Dv1.0")
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--coarse-mesh", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--resolution", type=int, default=1024, choices=(512, 1024, 1536))
    ap.add_argument("--steps", type=int, default=25)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--offload", action="store_true", help="keep most weights in system memory (slower, less VRAM)")
    ap.add_argument("--remove-background", action="store_true")
    a = ap.parse_args()

    say("PROGRESS 0.01 Loading Hi3D")
    import torch
    import trimesh
    from PIL import Image
    from sparc3d import Sparc3DPipeline

    image = Image.open(a.image)
    if a.remove_background:
        from rembg import remove
        image = remove(image.convert("RGBA"))
    coarse = trimesh.load(str(a.coarse_mesh), force="mesh", process=False)

    passes = {"n": 1}

    def progress(ev):
        passes["n"] = ev.num_passes
        done = (ev.pass_index + ev.step / max(1, ev.num_inference_steps)) / max(1, ev.num_passes)
        say(f"PROGRESS {0.1 + 0.85 * done:.3f} Refining · pass {ev.pass_index + 1}/{ev.num_passes} · step {ev.step}/{ev.num_inference_steps}")

    pipe = Sparc3DPipeline.from_pretrained(a.model, progress_callback=progress)
    if a.offload:
        pipe.enable_sequential_cpu_offload("cuda")
    else:
        pipe = pipe.to("cuda")
    say("PROGRESS 0.1 Refining")
    t0 = time.time()
    result = pipe(image, coarse, resolution=a.resolution, num_inference_steps=a.steps, seed=a.seed)
    say("PROGRESS 0.97 Saving")
    a.output.parent.mkdir(parents=True, exist_ok=True)
    result.mesh.export(str(a.output))
    peak = torch.cuda.max_memory_allocated() / 2**30 if torch.cuda.is_available() else 0
    say(f"INFO took {time.time() - t0:.0f}s peak_vram {peak:.1f}GB faces {len(result.mesh.faces)}")
    say("DONE", a.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
