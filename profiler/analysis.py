"""Build a public timeline from explicitly allowed fields, never raw records."""

import json
import math
from collections import Counter

from . import __version__, storage
from .events import PATTERNS, SOURCES
from .linux import IO_FIELDS
from .milestones import initialization
from .sensors import GPU_KEYS

EVENTS = {f"{source}.{key}" for source in SOURCES
          for key in (*PATTERNS, "unreadable", "skipped_chunk")}
SYSTEM = ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree", "pswpin", "pswpout",
          "pgmajfault", "disk_read_kb", "disk_write_kb", "cpu_some_pct", "io_some_pct",
          "io_full_pct", "memory_some_pct", "memory_full_pct")
WAIT = {"futex": "sync", "poll": "poll", "epoll": "poll", "nanosleep": "timer",
        "io_schedule": "storage", "wait_on_page": "storage", "folio_wait": "storage",
        "sock": "socket", "pipe": "pipe", "schedule_timeout": "timer"}
OVERHEAD = ("cpu_s", "cpu_pct", "gpu_helper_cpu_s", "peak_rss_kib", *IO_FIELDS)
STATES = frozenset("RSDTtZXIP")
LIMITS = {
    "timing": "Log timestamps reflect observation. Buffering, polling and manual reaction affect milestones.",
    "tasks": "CPU uses kernel ticks. Thread state and wait channels are instantaneous. Lock owners are unknown.",
    "app_io": "Live thread deltas omit short-lived tasks and inaccessible counters. Process values include waited-for children.",
    "logical_io": "rchar and wchar include pipes and terminals. Memory-mapped access may bypass these counters.",
    "physical_io": "Kernel byte accounting can differ from disk traffic due to caching, writeback and compression.",
    "disk": "Whole-device counters include other clients. Request means hide latency tails. Busy time alone cannot establish NVMe saturation.",
    "pressure": "PSI, RAM and swap cover the host. Overlapping stalls cannot be added to estimate savings.",
    "gpu": "GPU readings include other clients and carry sample age. Shader roles use thread names.",
    "overhead": "Collector CPU includes streaming writes. Main-thread I/O excludes GPU polling. Probe timing excludes serialization.",
}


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
    """Include sleeping and D-state workers even at zero CPU."""
    result = []
    for process in processes:
        key = (process.get("pid"), process.get("start"))
        alias = aliases.setdefault(key, len(aliases) + 1)
        selected_threads = []
        for thread in process["threads"]:
            identity = key + (thread["tid"], thread.get("born"))
            tid = aliases.setdefault(identity, len(aliases) + 1)
            state = thread["state"]
            selected_threads.append(dict(id=tid, role=thread_role(thread),
                                         leader=bool(thread["leader"]), cpu=numeric(thread["cpu"]),
                                         state=state if state in STATES else None,
                                         wait=wait_group(thread), **selected(thread, IO_FIELDS)))
        result.append(dict(id=alias, game=bool(process["game"]), cpu=numeric(process.get("cpu")),
                           threads=selected_threads, **selected(process, IO_FIELDS)))
    return result


def summarize(sample, aliases=None):
    processes = sample["processes"]
    games = [p for p in processes if p["game"]]
    threads = [t for p in processes for t in p["threads"]]
    game_threads = [t for p in games for t in p["threads"]]
    leaders = [t for t in game_threads if t["leader"]]
    shaders = [t for t in threads if t["shader"]]
    states = Counter(t["state"] for t in game_threads if t["state"] in STATES)
    waits = Counter(wait_group(t) for t in game_threads if t["state"] != "R")
    # Process counters include waited-for children. Only add per-task
    # deltas to the app total, retaining v0.1 totals for legacy samples.
    contributors = threads if "disks" in sample else processes
    return dict(**selected(sample, ("t", "dt", "cost_ms", "probe_cpu_ms")),
                disks={name: selected(values, storage.METRICS)
                       for name, values in sample.get("disks", {}).items()
                       if storage.DISK.fullmatch(name)},
                system=selected(sample["system"], SYSTEM),
                gpu=[selected(g, (*GPU_KEYS, "age_s")) for g in sample["gpu"]],
                events={key: numeric(v) for key, v in sample["events"].items() if key in EVENTS},
                activity=activity(processes, {} if aliases is None else aliases),
                processes=len(processes), games=len(games), threads=len(game_threads),
                app_cpu=aggregate(processes, "cpu"), game_cpu=aggregate(games, "cpu"),
                leader_cpu=aggregate(leaders, "cpu", max),
                leader_wait=wait_group(leaders[0]) if len(leaders) == 1 else None,
                states=dict(states), waits=dict(waits), hottest_cpu=aggregate(game_threads, "cpu", max),
                shader_cpu=aggregate(shaders, "cpu"), shader_threads=len(shaders),
                **{field: aggregate(contributors, field) for field in IO_FIELDS},
                major=aggregate(processes, "major"), minor=aggregate(processes, "minor"))


def signals(row):
    system = row["system"]
    if (row["states"].get("D") or row["waits"].get("storage")) and any(
            disk["read_ios"] for disk in row["disks"].values()):
        yield "blocked_during_reads"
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
    "blocked_during_reads": "Game D-state or storage wait sampled during reads on a mapped disk. Other clients can issue reads.",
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


def coverage(timeline, mapping):
    counts = Counter()
    for row in timeline:
        for process in row["activity"]:
            counts["process_samples"] += 1
            counts["process_io"] += all(process[k] is not None for k in IO_FIELDS)
            for thread in process["threads"]:
                counts["thread_samples"] += 1
                counts["thread_io"] += all(thread[k] is not None for k in IO_FIELDS)
                if thread["state"] != "R":
                    counts["sleeping"] += 1
                    counts["wait_known"] += thread["wait"] not in ("unknown", None)
    devices = sorted({name for item in mapping.values() for name in item["devices"]})
    fields = ("leader_cpu", "game_cpu", "app_cpu", "shader_cpu", "major", "minor", *IO_FIELDS)
    return dict(samples=len(timeline), processes=counts["process_samples"],
                timeline={k: sum(row[k] is not None for row in timeline) for k in fields},
                system={k: sum(row["system"][k] is not None for row in timeline) for k in SYSTEM},
                process_io=counts["process_io"], threads=counts["thread_samples"],
                thread_io=counts["thread_io"], sleeping=counts["sleeping"],
                wait_known=counts["wait_known"],
                gpu=sum(bool(row["gpu"]) for row in timeline),
                temperature=sum(any(g["temp_c"] is not None for g in row["gpu"]) for row in timeline),
                disks={name: sum(name in row["disks"] for row in timeline) for name in devices})


def disk_overlap(timeline, devices):
    """Count co-occurrences per device. A task may wait across multiple polls."""
    result = {}
    for name in devices:
        reads = [row for row in timeline if row["disks"].get(name, {}).get("read_ios")]
        blocked = [row for row in reads if row["states"].get("D") or row["waits"].get("storage")]
        preloading = [row for row in reads if any(
            thread["role"] == "preloader" and thread["wait"] == "storage"
            for process in row["activity"] if process["game"] for thread in process["threads"])]
        result[name] = dict(read_samples=len(reads), blocked_samples=len(blocked),
                            preloader_storage=len(preloading),
                            leader_sync_with_preloader_storage=sum(
                                row["leader_wait"] == "sync" for row in preloading))
    return result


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
    marks["menu_initialization"] = initialization(meta["app_id"], timeline, meta["interval"])
    marks["menu_interactive"] = marks["menu"]
    marks["collection_end"] = numeric(meta["marks"].get("collection_end", timeline[-1]["t"]))
    mapping = storage.public_mapping(meta.get("storage", {}))
    available = coverage(timeline, mapping)
    legacy = "version" not in meta
    phases = {}
    for start, end in (("request", "game_process"), ("game_process", "window"),
                       ("window", "menu"), ("game_process", "menu"), ("request", "menu"),
                       ("request", "menu_initialization"), ("menu_initialization", "menu_interactive"),
                       ("menu_interactive", "collection_end"), ("request", "collection_end")):
        if marks[start] is not None and marks[end] is not None and marks[end] >= marks[start]:
            phases[start + "_to_" + end] = round(marks[end] - marks[start], 3)
    warnings = []
    if legacy:
        warnings.append("Legacy capture. App I/O sums process counters and may include reaped children.")
    elif not available["disks"]:
        warnings.append("No backing disk identified. Only host counters are available.")
    elif any(n < len(timeline) for n in available["disks"].values()):
        warnings.append("Some device intervals are missing or counters reset.")
    if meta["app_id"] == 493520 and marks["menu_initialization"] is None:
        warnings.append("GTFO initialization signature absent or incomplete.")
    if (marks["menu"] is not None and marks["menu_initialization"] is not None
            and marks["menu"] < marks["menu_initialization"]):
        warnings.append("Menu marker precedes the observed log signature. Check buffering or manual timing.")
    if marks["game_process"] is None:
        warnings.append("Game process unidentified. Verify App ID and --exe.")
    if marks["menu"] is None:
        warnings.append("Incomplete run. No manual menu marker.")
    if marks["window"] is None:
        warnings.append("Window time unavailable.")
    if not any(row["gpu"] for row in timeline):
        warnings.append("No NVIDIA readings.")
    elif not available["temperature"]:
        warnings.append("GPU temperature unavailable.")
    if not any(row["read_bytes"] is not None for row in timeline):
        warnings.append("App storage counters unavailable.")
    if not counts:
        warnings.append("No recognized log events.")
    if any(k.endswith(("skipped_chunk", "unreadable")) for k in counts):
        warnings.append("Log coverage incomplete. Counts are lower bounds.")
    if any(row["cost_ms"] > meta["interval"] * 250 for row in timeline):
        warnings.append("Sampling took over 25% of the target interval at least once.")
    if any(row["dt"] > meta["interval"] * 1.5 for row in timeline):
        warnings.append("At least one sampling interval exceeded 1.5 times the target.")
    window = meta.get("window_source")
    return dict(version=__version__, app_id=int(meta["app_id"]), interval_s=numeric(meta["interval"]),
                storage=mapping, coverage=available, limitations=LIMITS,
                disk_overlap=disk_overlap(timeline, available["disks"]),
                app_io_basis="legacy_processes" if legacy else "live_threads",
                overhead=selected(meta.get("overhead", {}), OVERHEAD),
                log_sources=[s for s in SOURCES if s in meta.get("log_sources", [])],
                window_source=window if window in ("manual", "active_x11") else None,
                request_source="steam_cli" if meta.get("launch") else "manual",
                marks_s=marks, phases_s=phases, events=dict(counts), warnings=warnings,
                findings=findings(timeline), timeline=timeline)
