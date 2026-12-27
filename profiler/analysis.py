"""Build a public timeline from explicitly allowed fields, never raw records."""

import json
import math
from collections import Counter

from . import __version__
from .events import PATTERNS, SOURCES
from .sensors import GPU_KEYS

EVENTS = {f"{source}.{key}" for source in SOURCES
          for key in (*PATTERNS, "unreadable", "skipped_chunk")}
SYSTEM = ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree", "pswpin", "pswpout",
          "pgmajfault", "disk_read_kb", "disk_write_kb", "cpu_some_pct", "io_some_pct",
          "io_full_pct", "memory_some_pct", "memory_full_pct")
WAIT = {"futex": "sync", "poll": "poll", "epoll": "poll", "nanosleep": "timer",
        "io_schedule": "storage", "wait_on_page": "storage", "folio_wait": "storage",
        "sock": "socket", "pipe": "pipe", "schedule_timeout": "timer"}


def numeric(value):
    if type(value) in (int, float) and math.isfinite(value):
        return value
    return None


def selected(data, keys):
    return {key: numeric(data.get(key)) for key in keys}


def aggregate(rows, key, function=sum):
    values = [numeric(r.get(key)) for r in rows]
    valid = [v for v in values if v is not None]
    return round(function(valid), 2) if valid else None


def wait_group(thread):
    if not thread or thread["state"] == "R":
        return None
    wait = thread["wait"]
    if not wait:
        return "unknown"
    return next((group for key, group in WAIT.items() if key in wait), "other")


def thread_role(thread):
    name = thread["name"].lower()
    if name.startswith("loading.preload"):
        return "preloader"
    if name.startswith("unitymain"):
        return "unity_main"
    if thread["shader"]:
        return "compiler_candidate"
    if thread["leader"]:
        return "leader"
    return "worker"


def activity(processes, aliases):
    """Keep busy and diagnostic threads, with run-local identifiers."""
    result = []
    for process in processes:
        key = (process.get("pid"), process.get("start"))
        alias = aliases.setdefault(key, len(aliases) + 1)
        threads = sorted(process["threads"], key=lambda t: t["cpu"] or 0, reverse=True)
        selected_threads = []
        for index, thread in enumerate(threads):
            role = thread_role(thread)
            if role == "worker" and (index >= 3 or not thread["cpu"]):
                continue
            if role == "compiler_candidate" and not thread["cpu"]:
                continue
            tid = aliases.setdefault(key + (thread["tid"],), len(aliases) + 1)
            selected_threads.append(dict(id=tid, role=role, cpu=numeric(thread["cpu"]),
                                         wait=wait_group(thread)))
        result.append(dict(id=alias, game=bool(process["game"]), cpu=numeric(process.get("cpu")),
                           threads=selected_threads))
    return result


def summarize(sample, aliases=None):
    processes = sample["processes"]
    games = [p for p in processes if p["game"]]
    threads = [t for p in processes for t in p["threads"]]
    game_threads = [t for p in games for t in p["threads"]]
    leaders = [t for t in game_threads if t["leader"]]
    shaders = [t for t in threads if t["shader"]]
    states = Counter(t["state"] for t in game_threads if t["state"] in set("RSDTtZXIP"))
    return dict(**selected(sample, ("t", "dt", "cost_ms")),
                system=selected(sample["system"], SYSTEM),
                gpu=[selected(g, (*GPU_KEYS, "age_s")) for g in sample["gpu"]],
                events={key: numeric(v) for key, v in sample["events"].items() if key in EVENTS},
                activity=activity(processes, {} if aliases is None else aliases),
                processes=len(processes), games=len(games), threads=len(game_threads),
                app_cpu=aggregate(processes, "cpu"), game_cpu=aggregate(games, "cpu"),
                leader_cpu=aggregate(leaders, "cpu", max),
                leader_wait=wait_group(leaders[0]) if len(leaders) == 1 else None,
                states=dict(states), hottest_cpu=aggregate(game_threads, "cpu", max),
                shader_cpu=aggregate(shaders, "cpu"), shader_threads=len(shaders),
                read_bytes=aggregate(processes, "read_bytes"),
                write_bytes=aggregate(processes, "write_bytes"),
                major=aggregate(processes, "major"), minor=aggregate(processes, "minor"))


def signals(row):
    system = row["system"]
    if (row["leader_cpu"] or 0) >= 85:
        yield "busy_leader"
    if row["leader_wait"] == "sync" and row["leader_cpu"] is not None and row["leader_cpu"] < 20:
        yield "sync_wait"
    if (row["shader_cpu"] or 0) >= 40:
        yield "shader_workers"
    if (system["io_some_pct"] or 0) >= 10 and (
            row["states"].get("D") or row["major"] or row["read_bytes"]):
        yield "io_pressure"
    if (system["memory_some_pct"] or 0) >= 5 and (
            system["pswpin"] or system["pswpout"] or row["major"]):
        yield "memory_pressure"
    if (system["cpu_some_pct"] or 0) >= 20:
        yield "cpu_contention"
    for gpu in row["gpu"]:
        if (gpu["busy_pct"] or 0) >= 90:
            yield "gpu_busy"
        if gpu["total_mb"] and (gpu["vram_mb"] or 0) / gpu["total_mb"] >= 0.95:
            yield "vram_high"


NOTES = {
    "busy_leader": "Game leader used ≥85% of one core. Check asset and scene event timing.",
    "sync_wait": "Game leader sampled in a futex wait below 20% CPU. The lock owner is unknown.",
    "shader_workers": "Compiler-like thread names accounted for ≥40% of a core.",
    "io_pressure": "Host I/O PSI ≥10% coincided with app reads, major faults or D-state game threads.",
    "memory_pressure": "Host memory PSI ≥5% coincided with swap activity or app major faults.",
    "cpu_contention": "Host CPU PSI ≥20%. Other workloads may contribute.",
    "gpu_busy": "At least one GPU reported ≥90% utilization across all clients.",
    "vram_high": "Device memory use reached 95%. This alone cannot establish eviction.",
}


def findings(timeline):
    spans = {}
    for i, row in enumerate(timeline):
        for code in set(signals(row)):
            groups = spans.setdefault(code, [])
            if not groups or groups[-1][-1] != i - 1:
                groups.append([])
            groups[-1].append(i)
    result = []
    for code, groups in sorted(spans.items()):
        def duration(group):
            return sum(timeline[i]["dt"] for i in group)

        longest = max(groups, key=duration)
        first = timeline[longest[0]]
        last = timeline[longest[-1]]
        events = Counter()
        for i in longest:
            events.update(timeline[i]["events"])
        result.append(dict(signal=code, evidence=NOTES[code],
                           sampled_s=round(sum(map(duration, groups)), 3),
                           longest_s=round(duration(longest), 3),
                           start_s=round(first["t"] - first["dt"], 3),
                           end_s=last["t"], concurrent_events=dict(events)))
    return sorted(result, key=lambda item: -item["longest_s"])


def analyze(directory):
    meta = json.loads((directory / "meta.json").read_text())
    timeline = []
    counts = Counter()
    aliases = {}
    with (directory / "samples.jsonl").open() as stream:
        for line in stream:
            row = summarize(json.loads(line), aliases)
            timeline.append(row)
            counts.update(row["events"])
    if not timeline:
        raise ValueError("No samples in this run.")
    marks = selected(meta["marks"], ("request", "app_process", "game_process", "window", "menu"))
    phases = {}
    for start, end in (("request", "game_process"), ("game_process", "window"),
                       ("window", "menu"), ("game_process", "menu"), ("request", "menu")):
        if marks[start] is not None and marks[end] is not None and marks[end] >= marks[start]:
            phases[start + "_to_" + end] = round(marks[end] - marks[start], 3)
    warnings = []
    if marks["game_process"] is None:
        warnings.append("Game process unidentified. Verify App ID and --exe.")
    if marks["menu"] is None:
        warnings.append("Incomplete run. No manual menu marker.")
    if marks["window"] is None:
        warnings.append("Window time unavailable.")
    if not any(row["gpu"] for row in timeline):
        warnings.append("No NVIDIA readings.")
    if not any(row["read_bytes"] is not None for row in timeline):
        warnings.append("App storage counters unavailable.")
    if not counts:
        warnings.append("No recognized log events.")
    if any(k.endswith(("skipped_chunk", "unreadable")) for k in counts):
        warnings.append("Log coverage incomplete. Counts are lower bounds.")
    if any(row["cost_ms"] > meta["interval"] * 250 for row in timeline):
        warnings.append("Sampling took over 25% of the target interval at least once.")
    window = meta.get("window_source")
    return dict(version=__version__, app_id=int(meta["app_id"]), interval_s=numeric(meta["interval"]),
                window_source=window if window in ("manual", "active_x11") else None,
                request_source="steam_cli" if meta.get("launch") else "manual",
                marks_s=marks, phases_s=phases, events=dict(counts), warnings=warnings,
                findings=findings(timeline), timeline=timeline)
