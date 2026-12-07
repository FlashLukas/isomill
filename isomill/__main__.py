"""python -m isomill [--sim] [--port COM4] [--http 8765] [--no-browser]"""
from __future__ import annotations

import argparse
import shutil
import threading
import webbrowser
from pathlib import Path

import uvicorn

from .controller import Controller, UserError
from .server import create_app
from .settings import Settings


def main() -> None:
    ap = argparse.ArgumentParser(prog="isomill", description="PCB milling controller for Wegstr CNC machines")
    ap.add_argument("--sim", action="store_true", help="connect to the simulated machine")
    ap.add_argument("--sim-speed", type=float, default=1.0, help="run the simulated machine this many times faster")
    ap.add_argument("--port", default=None, help="serial port, e.g. COM4 (default: search)")
    ap.add_argument("--http", type=int, default=8765, help="web GUI port")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-connect", action="store_true", help="start without connecting")
    args = ap.parse_args()

    data_dir = Path.home() / ".isomill"
    old = Path.home() / ".pcbmill"          # the name before 2026-10-30
    if not data_dir.exists() and old.is_dir():
        shutil.copytree(old, data_dir)
        print(f"settings, saved position and height map copied from {old}")
    settings = Settings.load()
    ctl = Controller(settings, data_dir, sim_tick_ms=settings.tick_ms / max(args.sim_speed, 0.01))
    if not args.no_connect:
        try:
            ctl.connect("SIM" if args.sim else args.port)
        except UserError as e:
            ctl.log("error", f"connect: {e}")
    url = f"http://127.0.0.1:{args.http}/"
    print(f"isomill GUI at {url}  (logs and traces in {data_dir})")
    if not args.no_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    try:
        uvicorn.run(create_app(ctl), host="127.0.0.1", port=args.http, log_level="warning")
    finally:
        ctl.disconnect()


if __name__ == "__main__":
    main()
