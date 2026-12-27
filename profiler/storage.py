"""Map Linux mount points to backing disks and sample block-layer counters."""

import re
from pathlib import Path

from .linux import read

SYS = Path("/sys")
LOCATIONS = ("library", "game", "prefix")
FILESYSTEMS = {"btrfs", "ext2", "ext3", "ext4", "xfs", "f2fs", "ntfs", "ntfs3",
               "fuseblk", "vfat", "exfat", "overlay", "tmpfs", "nfs", "nfs4", "zfs"}
DISK = re.compile(r"nvme\d+(?:c\d+)?n\d+|[hsv]d[a-z]+|xvd[a-z]+|mmcblk\d+|pmem\d+")
METRICS = ("read_ios", "write_ios", "read_kib", "write_kib", "read_iops", "write_iops",
           "read_kib_s", "write_kib_s", "read_await_ms", "write_await_ms",
           "read_size_kib", "write_size_kib", "queue_depth", "busy_ms", "busy_pct",
           "in_flight", "elapsed_s")


def unescape(text):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), text)


def mount_for(path, mountinfo):
    target = path.resolve()
    best = None
    depth = -1
    for line in mountinfo.splitlines():
        left, _, right = line.partition(" - ")
        fields, details = left.split(), right.split()
        if len(fields) < 5 or len(details) < 2:
            continue
        mount = Path(unescape(fields[4]))
        if target.is_relative_to(mount) and len(mount.parts) >= depth:
            depth = len(mount.parts)
            best = (details[0], unescape(details[1]), fields[2])
    return best


def leaves(node, seen):
    """Collapse partitions and follow stacked devices to whole disks."""
    if node.name in seen or not node.exists():
        return set()
    seen.add(node.name)
    if (node / "partition").exists():
        return leaves(node.parent, seen)
    children = list((node / "slaves").glob("*"))
    if children:
        return set().union(*(leaves(child.resolve(), seen) for child in children))
    return {node.name} if DISK.fullmatch(node.name) else set()


def backing(path, mountinfo):
    mount = mount_for(path, mountinfo)
    if not mount:
        return dict(filesystem=None, devices=[])
    fs, source, number = mount
    # Btrfs mount IDs often have an anonymous major number (0).
    node = (SYS / "dev/block" / number).resolve()
    if not node.exists() and source.startswith("/dev/"):
        node = (SYS / "class/block" / Path(source).resolve().name).resolve()
    nodes = [node]
    if fs == "btrfs":
        for directory in (SYS / "fs/btrfs").glob("*/devices"):
            if (directory / node.name).exists():
                nodes = [member.resolve() for member in directory.iterdir()]
                break
    devices = set().union(*(leaves(member, set()) for member in nodes))
    return dict(filesystem=fs, devices=sorted(devices))


def topology(game):
    mounts = read(Path("/proc/self/mountinfo"))
    result = {}
    for name, path in zip(LOCATIONS, (game.apps, game.directory, game.prefix)):
        try:
            result[name] = backing(path, mounts)
            result[name]["inferred"] = not path.exists()
        except (OSError, RuntimeError):
            result[name] = dict(filesystem=None, devices=[], inferred=True)
    return result


def public_mapping(mapping):
    result = {}
    for location in LOCATIONS:
        item = mapping.get(location, {})
        fs = item.get("filesystem")
        result[location] = dict(
            filesystem=fs if fs in FILESYSTEMS else None,
            devices=sorted({d for d in item.get("devices", []) if DISK.fullmatch(d)}),
            inferred=bool(item.get("inferred")))
    return result


def snapshot(devices):
    result = {}
    for device in devices:
        fields = read(SYS / "block" / device / "stat").split()[:11]
        if len(fields) == 11 and all(field.isdigit() for field in fields):
            result[device] = [int(field) for field in fields]
    return result


def interval(current, previous, elapsed):
    """Sector units are always 512 bytes. Field 9 is an instantaneous gauge."""
    results = {}
    if elapsed <= 0:
        return results
    for name, values in current.items():
        if name not in previous:
            continue
        changes = [value - old for value, old in zip(values, previous[name])]
        if any(v < 0 for i, v in enumerate(changes) if i != 8):
            continue
        row = dict(elapsed_s=round(elapsed, 6), in_flight=values[8],
                   busy_ms=changes[9], busy_pct=round(changes[9] / (10 * elapsed), 3),
                   queue_depth=round(changes[10] / (1000 * elapsed), 4))
        for direction, index in (("read", 0), ("write", 4)):
            count, _, sectors, ticks = changes[index:index + 4]
            kib = sectors / 2
            row[direction + "_ios"] = count
            row[direction + "_kib"] = kib
            row[direction + "_iops"] = round(count / elapsed, 3)
            row[direction + "_kib_s"] = round(kib / elapsed, 3)
            row[direction + "_await_ms"] = round(ticks / count, 4) if count else None
            row[direction + "_size_kib"] = round(kib / count, 3) if count else None
        results[name] = row
    return results
