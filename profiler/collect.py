"""Coordinate collection from one launch request to the manual menu marker."""

import json
import os
import select
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .events import Logs
from .linux import Processes, system, system_interval
from .sensors import Nvidia, window_visible


def now():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def new_run(app):
    data = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    directory = data / "proton-startup-profiler" / str(app) / f"{stamp}-{uuid4().hex[:8]}"
    directory.mkdir(mode=0o700, parents=True)
    return directory


def save_meta(directory, meta):
    temp = directory / "meta.tmp"
    temp.write_text(json.dumps(meta, indent=2) + "\n")
    temp.replace(directory / "meta.json")


def record_starts(processes, marks):
    for key, group in (("app_process", processes),
                       ("game_process", [p for p in processes if p["game"]])):
        starts = [p["start"] for p in group if p["start"] >= -0.02]
        if starts and key not in marks:
            marks[key] = max(0, min(starts))
            print(f"{marks[key]:.3f}s  {key}", flush=True)


def wait_for_sample(deadline, origin, meta, interactive):
    marks = meta["marks"]
    while (remaining := deadline - now()) > 0:
        if not interactive:
            time.sleep(remaining)
            break
        if not select.select([sys.stdin], [], [], remaining)[0]:
            break
        line = sys.stdin.readline()
        if not line:
            return False
        stamp = round(now() - origin, 3)
        if line.strip().lower() == "w":
            marks["window"] = stamp
            meta["window_source"] = "manual"
            print(f"{stamp}s  window", flush=True)
        elif line.strip().lower() in ("", "m"):
            marks["menu"] = stamp
            break
    return interactive


def collect(game, args):
    processes = Processes(game, args.exe)
    if any(p["game"] for p in processes.scan(1, now())):
        raise ValueError("Game already running. Close it before measuring startup.")
    processes.previous.clear()
    logs = Logs(game, dict(args.log))
    directory = new_run(game.app)
    marks = {"request": 0}
    meta = dict(app_id=game.app, proton=args.proton, options=args.options,
                interval=args.interval, launch=args.launch, marks=marks)
    print(f"Private run: {directory}", flush=True)
    print("Type w + Enter for window if needed. Press Enter when the menu responds.", flush=True)
    gpu = Nvidia(args.interval, not args.no_gpu)
    client = None
    try:
        if not args.launch:
            input("Press Enter immediately before clicking Play in Steam. ")
        previous = system()
        origin = last = now()
        if args.launch:
            client = subprocess.Popen(["steam", "-applaunch", str(game.app)],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL)
        save_meta(directory, meta)
        deadline = origin + 0.25
        interactive = True
        with (directory / "samples.jsonl").open("x") as stream:
            while True:
                try:
                    interactive = wait_for_sample(deadline, origin, meta, interactive)
                except KeyboardInterrupt:
                    meta["interrupted"] = True
                stamp = now()
                elapsed = max(0.001, stamp - last)
                t = round(stamp - origin, 3)
                final = "menu" in marks or t >= args.timeout or meta.get("interrupted", False)
                current = system()
                rows = processes.scan(elapsed, origin)
                record_starts(rows, marks)
                if "window" not in marks and not final and window_visible(game.app, rows):
                    marks["window"] = round(now() - origin, 3)
                    meta["window_source"] = "active_x11"
                    print(f'{marks["window"]}s  active X11 window', flush=True)
                sample = dict(t=t, dt=round(elapsed, 4), system=system_interval(current, previous, elapsed),
                              processes=rows, gpu=gpu.sample(), events=logs.poll(final=final))
                sample["cost_ms"] = round((now() - stamp) * 1000, 3)
                stream.write(json.dumps(sample, separators=(",", ":")) + "\n")
                stream.flush()
                if final:
                    break
                previous, last = current, stamp
                deadline = min(origin + args.timeout, max(stamp + args.interval, now() + 0.05))
    except KeyboardInterrupt:
        meta["interrupted"] = True
    finally:
        gpu.close()
        if client:
            client.poll()
        save_meta(directory, meta)
    return directory
