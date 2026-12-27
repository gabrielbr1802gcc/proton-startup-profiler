import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from profiler import storage
from profiler.analysis import analyze, disk_overlap, signals, summarize
from profiler.linux import io_delta
from profiler.milestones import comparison_marks, initialization
from profiler.report import render
from profiler.sensors import gpu_line


class StorageTests(unittest.TestCase):
    def test_counters(self):
        old = {"sda": [0] * 11}
        old["sda"][8] = 9
        new = {"sda": [20, 1, 320, 40, 10, 2, 80, 50, 1, 1000, 3500]}
        row = storage.interval(new, old, 2)["sda"]
        self.assertEqual(row["read_iops"], 10)
        self.assertEqual(row["write_iops"], 5)
        self.assertEqual(row["read_kib_s"], 80)
        self.assertEqual(row["write_kib_s"], 20)
        self.assertEqual(row["read_size_kib"], 8)
        self.assertEqual(row["write_size_kib"], 4)
        self.assertEqual(row["read_await_ms"], 2)
        self.assertEqual(row["write_await_ms"], 5)
        self.assertEqual(row["queue_depth"], 1.75)
        self.assertEqual(row["busy_pct"], 50)
        self.assertEqual(row["in_flight"], 1)
        self.assertFalse(storage.interval(old, new, 2))
        self.assertFalse(storage.interval(new, {}, 2))
        self.assertFalse(storage.interval(new, old, 0))
        idle = storage.interval(new, new, 2)["sda"]
        self.assertIsNone(idle["read_await_ms"])
        self.assertIsNone(idle["write_size_kib"])
        self.assertEqual(idle["read_iops"], 0)

    def test_btrfs_stacked_and_repeated_devices(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(storage, "SYS", Path(tmp)):
            root = Path(tmp)
            disk = root / "block/nvme2n1"
            partition = disk / "nvme2n1p4"
            partition.mkdir(parents=True)
            (partition / "partition").write_text("4")
            block = root / "class/block"
            block.mkdir(parents=True)
            (block / partition.name).symlink_to(partition)
            members = root / "fs/btrfs/private-id/devices"
            members.mkdir(parents=True)
            (members / partition.name).symlink_to(partition)
            layer = root / "block/dm-1"
            (layer / "slaves").mkdir(parents=True)
            (layer / "slaves" / partition.name).symlink_to(partition)
            (root / "block/sda").mkdir()
            (layer / "slaves/sda").symlink_to(root / "block/sda")
            (members / layer.name).symlink_to(layer)
            mounts = ("1 0 0:1 / / rw - tmpfs tmpfs rw\n"
                      "2 1 0:38 /sub /Games\\040SSD rw - btrfs /dev/nvme2n1p4 rw")
            item = storage.backing(Path("/Games SSD/Steam"), mounts)
            self.assertEqual(item["filesystem"], "btrfs")
            self.assertEqual(item["devices"], ["nvme2n1", "sda"])
            self.assertEqual(storage.backing(Path("/Games SSD2"), mounts)["devices"], [])
            (disk / "stat").write_text("1 2 3")
            self.assertEqual(storage.snapshot(["nvme2n1"]), {})
            (disk / "stat").write_text(" ".join(map(str, range(17))))
            self.assertEqual(storage.snapshot(["nvme2n1"])["nvme2n1"], list(range(11)))

    def test_task_io_single_basis_and_blocked_workers(self):
        io = io_delta(dict(rchar=100, wchar=200, read_bytes=4096, write_bytes=0),
                      dict(rchar=20, wchar=30, read_bytes=0, write_bytes=1))
        self.assertEqual(io["rchar"], 80)
        self.assertIsNone(io["write_bytes"])
        task = dict(tid=10, born=11, name="private", state="D", leader=False, cpu=0,
                    wait="io_schedule", shader=False, **io)
        process = dict(game=True, threads=[task], read_bytes=16384, rchar=500)
        sample = dict(processes=[process], gpu=[], events={}, system={},
                      disks={"sda": {"read_ios": 2}, "private": {"read_ios": 1}})
        aliases = {}
        row = summarize(sample, aliases)
        self.assertEqual(row["activity"][0]["read_bytes"], 16384)
        self.assertEqual(row["read_bytes"], 4096)
        self.assertEqual(row["rchar"], 80)
        self.assertEqual(row["waits"], {"storage": 1})
        self.assertIn("blocked_during_reads", list(signals(row)))
        self.assertNotIn("private", json.dumps(row))
        worker = row["activity"][0]["threads"][0]
        self.assertEqual(worker["state"], "D")
        task.update(born=12, read_bytes=None)
        next_row = summarize(sample, aliases)
        self.assertNotEqual(worker["id"], next_row["activity"][0]["threads"][0]["id"])
        self.assertIsNone(next_row["read_bytes"])
        del sample["disks"]
        self.assertEqual(summarize(sample)["read_bytes"], 16384)

    def test_overlap_per_device(self):
        row = dict(disks={"sda": {"read_ios": 4}, "sdb": {"read_ios": 0}},
                   states={"D": 1}, waits={"storage": 1}, leader_wait="sync",
                   activity=[dict(game=True, threads=[dict(role="preloader", wait="storage")])])
        stats = disk_overlap([row, dict(row, leader_wait=None)], ["sda", "sdb"])
        self.assertEqual(stats["sda"]["leader_sync_with_preloader_storage"], 1)
        self.assertEqual(stats["sda"]["blocked_samples"], 2)
        self.assertEqual(stats["sdb"]["preloader_storage"], 0)

    def test_allowlist(self):
        mapping = storage.public_mapping({"game": {"devices": ["sda", "/dev/private"],
                                                   "filesystem": "private", "serial": "private"}})
        self.assertNotIn("private", json.dumps(mapping))
        self.assertEqual(gpu_line("0, 12, 600, 4096, 410, 810, 54.50")["temp_c"], 54.5)


class MarkerTests(unittest.TestCase):
    def test_gtfo_burst_and_legacy_report(self):
        rows = [{"t": 1, "events": {"unity.menu_reference": 1}},
                {"t": 20, "events": {"unity.rundown": 128}},
                {"t": 21, "events": {"unity.menu_reference": 22, "unity.playfab": 2}}]
        old = {"app_id": 493520, "version": "0.1.0", "marks_s": {"menu": 27},
               "timeline": rows + [{"t": 27, "events": {}}]}
        marks = comparison_marks(old)
        self.assertEqual(marks["menu_initialization"], 21)
        self.assertEqual(marks["menu_interactive"], 27)
        self.assertEqual(marks["collection_end"], 27)
        self.assertNotIn("menu_initialization", old["marks_s"])
        self.assertIsNone(initialization(123, rows, 1))
        self.assertIsNone(initialization(493520, rows[:2], 1))
        rows[-1]["t"] = 28
        self.assertIsNone(initialization(493520, rows, 1))

    def test_legacy_reanalysis(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            meta = dict(app_id=7, launch=True, interval=1, marks={"request": 0, "menu": 1})
            sample = dict(t=1, dt=1, cost_ms=5, gpu=[], events={}, system={},
                          processes=[dict(game=True, read_bytes=7, threads=[])])
            (directory / "meta.json").write_text(json.dumps(meta))
            (directory / "samples.jsonl").write_text(json.dumps(sample) + "\n")
            report = analyze(directory)
            self.assertEqual(report["app_io_basis"], "legacy_processes")
            self.assertEqual(report["timeline"][0]["read_bytes"], 7)
            self.assertEqual(report["marks_s"]["menu_interactive"], 1)
            self.assertIsNone(report["marks_s"]["menu_initialization"])
            self.assertIn("Legacy capture", render(report))
