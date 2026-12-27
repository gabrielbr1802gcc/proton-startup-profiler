"""Linux counters. A missing counter stays unknown, including on the first sample."""

import os
import re
from collections import Counter
from contextlib import suppress
from pathlib import Path

PROC = Path("/proc")
HZ = os.sysconf("SC_CLK_TCK")
PAGE_KB = os.sysconf("SC_PAGE_SIZE") // 1024
IO_FIELDS = ("rchar", "wchar", "read_bytes", "write_bytes")
SHADER = re.compile(r"shader|dxvk[- ]?(?:comp|pipe)|pipeline|fossilize|vkd3d[- ]?comp", re.I)


def read(path):
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def numbers(path):
    result = {}
    for line in read(path).splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[1].isdigit():
            result[fields[0].rstrip(":")] = int(fields[1])
    return result


def stat(path):
    data = read(path / "stat")
    head, _, rest = data.rpartition(")")
    fields = rest.split()
    if len(fields) < 22:
        return None
    return dict(name=head.partition("(")[2], state=fields[0], parent=int(fields[1]),
                minor=int(fields[7]), major=int(fields[9]), ticks=int(fields[11]) + int(fields[12]),
                born=int(fields[19]), rss_kb=int(fields[21]) * PAGE_KB)


def delta(current, previous, key):
    if key in current and key in previous and current[key] >= previous[key]:
        return current[key] - previous[key]
    return None


def io_delta(current, previous):
    return {key: delta(current, previous, key) for key in IO_FIELDS}


def system():
    mem = numbers(PROC / "meminfo")
    result = {k: mem.get(k) for k in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree")}
    vm = numbers(PROC / "vmstat")
    for k in ("pswpin", "pswpout", "pgmajfault"):
        result[k] = vm.get(k)
    for kind in ("cpu", "io", "memory"):
        for line in read(PROC / "pressure" / kind).splitlines():
            level, *fields = line.split()
            result[f"{kind}_{level}"] = int(dict(f.split("=") for f in fields)["total"])
    # Count physical devices once, excluding partitions and virtual layers.
    disks = Counter()
    for line in read(PROC / "diskstats").splitlines():
        fields = line.split()
        if len(fields) >= 14 and re.fullmatch(r"sd[a-z]+|hd[a-z]+|nvme\d+n\d+|mmcblk\d+|vd[a-z]+", fields[2]):
            disks["disk_read_kb"] += int(fields[5]) // 2
            disks["disk_write_kb"] += int(fields[9]) // 2
    result.update(disks)
    return {k: v for k, v in result.items() if v is not None}


def system_interval(current, previous, elapsed):
    result = {}
    for key, value in current.items():
        if key.startswith(("Mem", "Swap")):
            result[key] = value
            continue
        change = delta(current, previous, key)
        if change is None:
            continue
        if key.endswith(("_some", "_full")):
            result[key + "_pct"] = round(change / elapsed / 10000, 2)
        else:
            result[key] = change
    return result


def matches_app(path, app):
    keys = (b"SteamAppId", b"SteamGameId", b"STEAM_COMPAT_APP_ID")
    try:
        with (path / "environ").open("rb") as env:
            fields = env.read(262144).split(b"\0")
    except OSError:
        return False
    return any(key + b"=" + str(app).encode() in fields for key in keys)


def game_process(path, game, name, exe):
    target = exe or ("GTFO.exe" if game.app == 493520 else None)
    if target:
        if name.lower() == target.lower():
            return True
        # Wine can expose a truncated comm or wine-preloader.
        argv = read(path / "cmdline").split("\0")
        first = argv[0].replace("\\", "/").split("/")[-1]
        return first.lower() == target.lower()
    location = str(game.directory.resolve()) + "/"
    with suppress(OSError):
        if str((path / "exe").readlink()).startswith(location):
            return True
    return name.lower().endswith(".exe") and name.lower() not in {
        "wineboot.exe", "services.exe", "explorer.exe", "svchost.exe", "winedevice.exe",
        "plugplay.exe", "rpcss.exe", "tabtip.exe", "conhost.exe", "steam.exe",
        "start.exe", "rundll32.exe", "cmd.exe", "steamservice.exe",
    }


def measure(data, old, elapsed):
    ticks = delta(data, old, "ticks")
    return dict(cpu=None if ticks is None else round(ticks * 100 / HZ / elapsed, 2),
                minor=delta(data, old, "minor"), major=delta(data, old, "major"))


class Processes:
    def __init__(self, game, exe):
        self.game = game
        self.exe = exe
        self.previous = {}
        self.known = set()
        self.candidates = {}

    def scan(self, elapsed, origin):
        current = {}
        rows = []
        live = {}
        # New processes are checked repeatedly during exec transitions.
        for path in PROC.iterdir():
            if not path.name.isdigit() or path.name == str(os.getpid()):
                continue
            pid = int(path.name)
            try:
                if path.stat().st_uid != os.getuid():
                    continue
            except OSError:
                continue
            info = stat(path)
            if not info or info["state"] == "Z":
                continue
            key = (pid, info["born"])
            live[pid] = (key, info, path)
        identified = set()
        for pid, (key, info, path) in live.items():
            if key in self.known:
                identified.add(pid)
                continue
            name, attempts = self.candidates.get(key, ("", 0))
            if name != info["name"]:
                attempts = 0
            if attempts < 3:
                self.candidates[key] = info["name"], attempts + 1
                if matches_app(path, self.game.app):
                    identified.add(pid)
        # Include children that clear their environment.
        changed = True
        while changed:
            before = len(identified)
            identified.update(pid for pid, (_, info, _) in live.items()
                              if info["parent"] in identified)
            changed = len(identified) != before
        self.known = {live[pid][0] for pid in identified}
        self.candidates = {key: self.candidates[key] for key, _, _ in live.values()
                           if key in self.candidates}
        for pid in sorted(identified):
            key, info, path = live[pid]
            is_game = game_process(path, self.game, info["name"], self.exe)
            io = numbers(path / "io")
            info.update(io)
            old = self.previous.get(key, {})
            row = dict(pid=pid, name=info["name"], game=is_game, state=info["state"],
                       start=round(info["born"] / HZ - origin, 3), rss_kb=info["rss_kb"],
                       **io_delta(info, old),
                       threads=[], **measure(info, old, elapsed))
            current[key] = info
            with suppress(OSError):
                for task in (path / "task").iterdir():
                    thread = stat(task)
                    if not thread:
                        continue
                    tid = int(task.name)
                    tkey = key + (tid, thread["born"])
                    thread.update(numbers(task / "io"))
                    prior = self.previous.get(tkey, {})
                    current[tkey] = thread
                    wait = read(task / "wchan").strip() if thread["state"] != "R" else ""
                    row["threads"].append(dict(
                        tid=tid, born=thread["born"], name=thread["name"], state=thread["state"],
                        leader=pid == tid, shader=bool(SHADER.search(thread["name"])),
                        wait=None if wait in ("", "0", "-") else wait,
                        **io_delta(thread, prior), **measure(thread, prior, elapsed)))
            rows.append(row)
        self.previous = current
        return rows
