"""Optional desktop and GPU probes, each with bounded lifetime."""

import os
import re
import shutil
import subprocess
import threading
import time

GPU_KEYS = ("index", "busy_pct", "vram_mb", "total_mb", "graphics_mhz", "memory_mhz", "temp_c")
GPU_QUERY = "index,utilization.gpu,memory.used,memory.total,clocks.gr,clocks.mem,temperature.gpu"


def gpu_line(line):
    parts = [v.strip() for v in line.split(",")]
    if len(parts) == len(GPU_KEYS) and parts[0].isdigit():
        return dict(zip(GPU_KEYS, [float(v) if re.fullmatch(r"\d+(?:\.\d+)?", v) else None
                                   for v in parts]))


class Nvidia:
    def __init__(self, interval, enabled):
        self.latest = {}
        self.lock = threading.Lock()
        self.process = None
        self.timeout = 2.5 * max(interval, 1)
        if enabled and shutil.which("nvidia-smi"):
            try:
                self.process = subprocess.Popen(
                    ["nvidia-smi", "--query-gpu=" + GPU_QUERY, "--format=csv,noheader,nounits",
                     "-lms", str(int(max(interval, 1) * 1000))],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace")
            except OSError:
                return
            self.worker = threading.Thread(target=self.collect, daemon=True)
            self.worker.start()

    def collect(self):
        for line in self.process.stdout:
            gpu = gpu_line(line)
            if gpu:
                with self.lock:
                    self.latest[gpu["index"]] = time.monotonic(), gpu

    def sample(self):
        now = time.monotonic()
        with self.lock:
            return [dict(gpu, age_s=round(now - stamp, 3))
                    for stamp, gpu in self.latest.values() if now - stamp < self.timeout]

    def close(self):
        if self.process:
            self.process.terminate()
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.worker.join(timeout=1)
            self.process.stdout.close()


def window_visible(app, processes):
    """A focused X11/XWayland client is a proxy for presentation."""
    if not os.getenv("DISPLAY") or not shutil.which("xprop"):
        return False
    pids = {p["pid"] for p in processes if p["game"]}
    if not pids:
        return False

    def query(*args):
        return subprocess.check_output(["xprop", *args], timeout=0.25,
                                       stderr=subprocess.DEVNULL, text=True, errors="replace")

    try:
        active = re.search(r"0x[0-9a-f]+", query("-root", "_NET_ACTIVE_WINDOW"), re.I)
        if not active or active.group() == "0x0":
            return False
        props = query("-id", active.group(), "_NET_WM_PID", "WM_CLASS")
        pid = re.search(r"_NET_WM_PID.*?=\s*(\d+)", props)
        return bool((pid and int(pid[1]) in pids) or f'"steam_app_{app}"' in props.lower())
    except (OSError, subprocess.SubprocessError):
        return False
