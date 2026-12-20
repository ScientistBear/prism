#!/usr/bin/env python3
"""Start Prism, the local AI workstation.

    python run.py            # http://127.0.0.1:8420
    python run.py --open     # and open it in your browser

Environment (optional):
    PRISM_PORT        port to listen on (default 8420)
    PRISM_HOST        address to bind (default 127.0.0.1; use 0.0.0.0 to reach it from your LAN)
    PRISM_DATA        where chats, gallery, uploads and settings live (default ./data)
    PRISM_COMFY_DIR   your ComfyUI folder if it isn't next to this one
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="Prism local AI workstation")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PRISM_PORT", 8420)))
    ap.add_argument("--host", default=os.environ.get("PRISM_HOST", "127.0.0.1"))
    ap.add_argument("--open", action="store_true", help="open the UI in a browser")
    ap.add_argument("--log", help="write output to this file (the Windows launcher runs Prism without a console)")
    args = ap.parse_args()
    if os.name == "nt":  # engines and tools Prism starts read and write UTF-8, whatever language Windows uses
        os.environ.setdefault("PYTHONUTF8", "1")
    if args.log or sys.stdout is None:  # pythonw.exe has no stdout at all
        log_path = Path(args.log) if args.log else ROOT / "data" / "logs" / "prism.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(log_path, "a", buffering=1, encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpcore", "websockets"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    url = f"http://{'127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host}:{args.port}"
    print(f"\n  Prism is starting at {url}\n", flush=True)
    if args.open:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    # remote.py reads these to know where Tailscale should send phone traffic
    os.environ["PRISM_PORT"] = str(args.port)
    os.environ["PRISM_HOST"] = args.host
    from prism import procs
    from prism.server import app
    # a closed terminal sends SIGHUP: treat it like Ctrl+C so the engines get stopped (Windows has no SIGHUP)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, lambda *_: os.kill(os.getpid(), signal.SIGTERM))
    from prism import updater
    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, log_level="warning", timeout_graceful_shutdown=2))
    updater.SERVER = server  # an update stops it with should_exit (a signal would end the process after shutdown)
    try:
        server.run()
        if not server.started and not updater.RESTART:
            sys.exit(3)  # couldn't start (the port is taken, say)
    finally:
        if not updater.RESTART:
            procs.shutdown()  # stop the engines Prism started, even if the server didn't shut down cleanly
    if updater.RESTART:  # updated: start the new version (in this same process on Linux; the engines keep running)
        print("\n  Prism updated: restarting\n", flush=True)
        from prism import system
        system.restart_self()


if __name__ == "__main__":
    main()
