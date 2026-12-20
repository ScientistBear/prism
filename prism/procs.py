"""Start and stop the engines (Ollama, ComfyUI) and read the GPU.

When Prism runs inside a distrobox/toolbox container the NVIDIA driver and the engines live
on the host, so commands are hopped there with distrobox-host-exec. On Windows they run directly,
with no console window, and are stopped by process id.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

import httpx

from . import config, system

log = logging.getLogger("prism.procs")

IN_CONTAINER = Path("/run/.containerenv").exists() or Path("/.dockerenv").exists()
HOST_EXEC = shutil.which("distrobox-host-exec") if IN_CONTAINER else None


def host_cmd(args: list[str]) -> list[str]:
    return [HOST_EXEC, *args] if HOST_EXEC else args


async def host_run(args: list[str], timeout: float = 10) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *host_cmd(args), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            **({"creationflags": subprocess.CREATE_NO_WINDOW} if system.WINDOWS else {}),
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        return proc.returncode or 0, out.decode(errors="replace")
    except (asyncio.TimeoutError, FileNotFoundError, OSError) as e:
        return 1, str(e)


class Engine:
    def __init__(self, name: str):
        self.name = name
        self.proc: subprocess.Popen | None = None
        self.started_by_us = False
        self.starting: asyncio.Task | None = None
        self.last_error = ""

    @property
    def logfile(self) -> Path:
        return config.LOGS_DIR / f"{self.name}.log"


OLLAMA = Engine("ollama")
COMFY = Engine("comfyui")


async def _up(url: str) -> bool:
    if system.port_closed(url):
        return False
    try:
        async with httpx.AsyncClient(timeout=2 if "/api/share/" not in url else 6) as c:
            r = await c.get(url)
            if "/api/share/" in url:  # another computer refusing (sharing off, wrong key) isn't up
                return r.status_code == 200
            return r.status_code < 500
    except Exception:
        return False


async def ollama_up() -> bool:
    return await _up(config.get("ollama_url") + "/api/version")


async def comfy_up() -> bool:
    return await _up(config.get("comfy_url") + "/system_stats")


MARKER = config.DATA / "engines.json"


def _marks() -> dict:
    try:
        return json.loads(MARKER.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _mark(name: str, on: bool, pid: int = 0):
    m = _marks()
    m[name] = on
    m[f"{name}_pid"] = pid if on else 0
    MARKER.write_text(json.dumps(m), encoding="utf-8")


def _spawn(engine: Engine, args: list[str], cwd: str | None = None, env: dict | None = None):
    fh = open(engine.logfile, "ab")
    engine.proc = subprocess.Popen(
        args, cwd=cwd, stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        env={**os.environ, **env} if env else None, **system.detached(),
    )
    engine.started_by_us = True
    _mark(engine.name, True, engine.proc.pid)


def adopt():
    """Engines a previous Prism run started (and couldn't stop) are ours to stop again."""
    m = _marks()
    OLLAMA.started_by_us = bool(m.get(OLLAMA.name))
    COMFY.started_by_us = bool(m.get(COMFY.name))


async def ensure_ollama(wait: float = 30) -> bool:
    from . import borrow, cloud
    if borrow.wanted("chat"):  # another of your computers runs the chat models
        if await ollama_up():
            OLLAMA.last_error = ""
            return True
        OLLAMA.last_error = borrow.STATE["error"] or f"{borrow.host_name()} isn't answering."
        return False
    if cloud.wanted("chat"):
        try:
            return await cloud.ensure("chat")
        except cloud.CloudError as e:
            OLLAMA.last_error = str(e)
            return False
    if await ollama_up():
        return True
    s = config.load()
    if not s.get("manage_ollama"):
        return False
    if OLLAMA.starting and not OLLAMA.starting.done():
        return await OLLAMA.starting

    async def start():
        env = {
            "OLLAMA_FLASH_ATTENTION": "1" if s.get("ollama_flash_attention") else "0",
            "OLLAMA_KV_CACHE_TYPE": s.get("ollama_kv_cache") or "f16",
            "OLLAMA_MAX_LOADED_MODELS": "1",
            "OLLAMA_HOST": s["ollama_url"].split("://", 1)[-1],
            # Ollama puts all its download parts on one HTTP/2 connection, which crawled at 2 MB/s from Hugging
            # Face here; over HTTP/1.1 each part gets its own connection (58 MB/s for the same model)
            "GODEBUG": "http2client=0",
        }
        log.info("starting ollama serve")
        try:
            if HOST_EXEC:  # the host doesn't see this container's environment: pass it along
                _spawn(OLLAMA, host_cmd(["env", *[f"{k}={v}" for k, v in env.items()], "ollama", "serve"]))
            else:
                exe = system.find_program("ollama", (r"%LOCALAPPDATA%\Programs\Ollama", r"%ProgramFiles%\Ollama"))
                if not exe:
                    OLLAMA.last_error = "Ollama isn't installed. Get it from ollama.com."
                    return False
                _spawn(OLLAMA, [exe, "serve"], env=env)
        except Exception as e:
            OLLAMA.last_error = f"could not start ollama: {e}"
            return False
        for _ in range(int(wait * 4)):
            await asyncio.sleep(0.25)
            if await ollama_up():
                return True
        OLLAMA.last_error = "ollama did not come up; see data/logs/ollama.log"
        return False

    OLLAMA.starting = asyncio.ensure_future(start())
    return await OLLAMA.starting


async def ensure_comfy(wait: float = 120) -> bool:
    from . import borrow, cloud
    if borrow.wanted("media"):  # jobs go to the other computer, whose Prism runs its own ComfyUI
        COMFY.last_error = f"Pictures and video run on {borrow.host_name()}."
        return False
    if cloud.wanted("media"):
        try:
            return await cloud.ensure("media")
        except cloud.CloudError as e:
            COMFY.last_error = str(e)
            return False
    if await comfy_up():
        return True
    s = config.load()
    cdir = s.get("comfy_dir")
    if not s.get("manage_comfy") or not cdir or not Path(cdir, "main.py").exists():
        COMFY.last_error = "ComfyUI folder not found. Set it in Settings."
        return False
    if COMFY.starting and not COMFY.starting.done():
        return await COMFY.starting

    async def start():
        port = s["comfy_url"].rsplit(":", 1)[-1].strip("/")
        extra = ["--listen", "127.0.0.1", "--port", port, "--preview-method", "auto", "--disable-auto-launch"]
        run_sh = Path(cdir) / "run.sh"
        venv_py = system.venv_python(Path(cdir))
        portable_py = Path(cdir).parent / "python_embeded" / "python.exe"  # ComfyUI's Windows portable build
        if run_sh.exists() and not system.WINDOWS:
            args = [str(run_sh), *extra]  # the user's launcher already knows how to reach the GPU
        elif venv_py.exists():
            args = host_cmd([str(venv_py), "main.py", *extra])
        elif system.WINDOWS and portable_py.exists():
            args = [str(portable_py), "-s", "main.py", "--windows-standalone-build", *extra]
        else:
            args = host_cmd(["python" if system.WINDOWS else "python3", "main.py", *extra])
        for attempt in range(2):  # a previous instance may still be releasing the port
            log.info("starting ComfyUI: %s", " ".join(args))
            try:
                _spawn(COMFY, args, cwd=cdir)
            except Exception as e:
                COMFY.last_error = f"could not start ComfyUI: {e}"
                return False
            for _ in range(int(wait * 2)):
                await asyncio.sleep(0.5)
                if await comfy_up():
                    COMFY.last_error = ""
                    return True
                if COMFY.proc and COMFY.proc.poll() is not None:
                    COMFY.last_error = "ComfyUI exited while starting; see data/logs/comfyui.log"
                    break
            else:
                COMFY.last_error = "ComfyUI did not come up in time; see data/logs/comfyui.log"
                return False
            await asyncio.sleep(3)
        return False

    COMFY.starting = asyncio.ensure_future(start())
    return await COMFY.starting


def stop(engine: Engine) -> bool:
    """Stop one engine, if Prism started it. Returns False for an engine started elsewhere."""
    if not engine.started_by_us:
        return False
    if engine is COMFY:
        port = config.load()["comfy_url"].rsplit(":", 1)[-1].strip("/")
        # anchored so it matches the python process itself, not wrappers whose arguments contain it
        _kill(COMFY, rf"^[^ ]*python[0-9.]* main\.py --listen 127\.0\.0\.1 --port {port}")
    else:
        _kill(OLLAMA, r"^([^ ]*/)?ollama serve")
    return True


def shutdown():
    """Stop engines that Prism started (an engine you started yourself is left running)."""
    stop(COMFY)
    stop(OLLAMA)


def _kill(engine: Engine, pattern: str):
    if system.WINDOWS:  # by process id: this run's, or the one a previous run started
        pid = engine.proc.pid if engine.proc and engine.proc.poll() is None else int(_marks().get(f"{engine.name}_pid") or 0)
        try:
            system.kill_tree(pid)
        except Exception:
            pass
        engine.proc = None
        engine.started_by_us = False
        _mark(engine.name, False)
        return
    try:
        if engine.proc and engine.proc.poll() is None:
            engine.proc.terminate()
    except Exception:
        pass
    try:
        subprocess.run(host_cmd(["pkill", "-TERM", "-f", pattern]), timeout=5, capture_output=True)
    except Exception:
        pass
    engine.started_by_us = False
    _mark(engine.name, False)


# ---------------------------------------------------------------- GPU

async def gpu_info() -> dict:
    code, out = await host_run(
        ["nvidia-smi", "--query-gpu=name,memory.total,memory.used,utilization.gpu,temperature.gpu", "--format=csv,noheader,nounits"],
        timeout=5,
    )
    if code != 0 or not out.strip():
        return {"available": False}
    gpus = []

    def num(s: str):
        # newer drivers (620.x) print decimals, e.g. a temperature of "46.09"; "[N/A]" means not reported
        try:
            return int(round(float(s)))
        except ValueError:
            return None

    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 5 and num(parts[1]) is not None:
            gpus.append({
                "name": parts[0], "vram_total": num(parts[1]), "vram_used": num(parts[2]) or 0,
                "util": num(parts[3]) or 0, "temp": num(parts[4]),
            })
    return {"available": bool(gpus), "gpus": gpus}


def ram_info() -> dict:
    return system.ram_info()
