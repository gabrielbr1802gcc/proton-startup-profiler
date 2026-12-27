import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from profiler.analysis import analyze, findings, signals, summarize
from profiler.__main__ import share
from profiler.events import Tail, BUDGET
from profiler.linux import stat, system_interval
from profiler.report import render
from profiler.sensors import gpu_line, window_visible
from profiler.steam import discover


class Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.apps = self.root / "Second Library/steamapps"
        self.apps.mkdir(parents=True)
        (self.apps / "appmanifest_493520.acf").write_text('"installdir" "GTFO"\n')
        self.steam = self.root / "Steam"
        (self.steam / "steamapps").mkdir(parents=True)
        (self.steam / "steamapps/libraryfolders.vdf").write_text(
            f'"libraryfolders"\n{{\n"0"\n{{\n"path" "{self.apps.parent}"\n}}\n}}\n')

    def test_discover(self):
        game = discover(493520, self.steam)
        self.assertEqual(game.directory, self.apps / "common/GTFO")
        with self.assertRaises(ValueError):
            discover(1, self.steam)

    def test_log_tail(self):
        path = self.root / "Player.log"
        path.write_bytes(b"Voice Starvation\n")
        reader = Tail()
        self.assertFalse(reader.read(path, baseline=True))
        with path.open("ab") as stream:
            stream.write(b"Loading.PreloadManager tim")
        self.assertFalse(reader.read(path))
        with path.open("ab") as stream:
            stream.write(b"ed out\n0120:err:combase:Windows.System.DispatcherQueue\n")
        self.assertEqual(reader.read(path), {"preload_timeout": 1, "dispatcher": 1})
        path.write_bytes(b"DXVK\n" + b"A" * 200 + b"\n")
        self.assertEqual(reader.read(path), {"dxvk": 1})
        path.rename(self.root / "old")
        path.write_bytes(b"Voice Starvation\nVoice Starvation\n")
        self.assertEqual(reader.read(path), {"audio_starvation": 2})
        path.write_bytes(b"a" * (BUDGET + 99) + b"\nLoading Prefab\n")
        self.assertEqual(reader.read(path), {"skipped_chunk": 1, "asset": 1})

    def test_linux(self):
        self.assertGreater(stat(Path("/proc/self"))["born"], 0)
        self.assertEqual(system_interval({"io_some": 500001, "pswpin": 3},
                                         {"io_some": 1, "pswpin": 5}, 2), {"io_some_pct": 25})
        self.assertEqual(gpu_line("0, 23, 1030, 4096, 1415, [N/A], 65")["temp_c"], 65)
        self.assertIsNone(gpu_line("NVIDIA unavailable"))

    @patch.dict(os.environ, DISPLAY=":1")
    @patch("profiler.sensors.shutil.which", return_value="xprop")
    @patch("profiler.sensors.subprocess.check_output")
    def test_window(self, output, which):
        output.side_effect = ["window id # 0x123", "_NET_WM_PID(CARDINAL) = 50"]
        self.assertTrue(window_visible(123, [{"pid": 50, "game": True}]))

    def test_analysis_privacy_and_intervals(self):
        private = "<name@example.com>"
        thread = dict(tid=1, leader=True, name=private, state="S", wait="futex_" + private,
                      cpu=10, shader=False)
        sample = dict(t=1, dt=1, cost_ms=1, system={private: private, "MemAvailable": private},
                      gpu=[{"index": 0, "serial": private}], events={"unity.asset": 3, private: 1},
                      processes=[dict(name=private, game=True, threads=[thread])])
        row = summarize(sample)
        self.assertNotIn(private, json.dumps(row))
        self.assertEqual(row["leader_wait"], "sync")
        entries = [row, dict(row, t=2), dict(row, t=3, leader_wait=None), dict(row, t=4)]
        signal = findings(entries)[0]
        self.assertEqual(signal["sampled_s"], 3)
        self.assertEqual(signal["longest_s"], 2)
        self.assertEqual(signal["concurrent_events"], {"unity.asset": 6})

    def test_pressure_needs_activity(self):
        sample = dict(t=1, dt=1, cost_ms=1, processes=[], gpu=[], events={},
                      system={"io_some_pct": 28, "memory_some_pct": 11})
        row = summarize(sample)
        self.assertFalse(list(signals(row)))
        row["major"] = 2
        self.assertEqual(set(signals(row)), {"io_pressure", "memory_pressure"})

    def test_export_cleanup(self):
        folder = self.root / "handoff"
        folder.mkdir()
        with patch("profiler.__main__.tempfile.mkdtemp", return_value=str(folder)), \
                patch("profiler.__main__.pwd.getpwnam") as user, \
                patch("profiler.__main__.subprocess.run", side_effect=PermissionError):
            user.return_value.pw_uid = os.getuid() + 1
            with self.assertRaises(PermissionError):
                share({"test": True}, "analyst")
        self.assertFalse(folder.exists())

    @unittest.skipIf(os.getuid() == 0, "Run desktop CLI as an unprivileged account")
    def test_cli(self):
        # Real Linux process, fake Steam client. No game or real user data required.
        client = self.root / "steam"
        client.write_text("""#!/bin/bash
export SteamAppId="$2"
exec -a GTFO.exe /usr/bin/sleep 3
""")
        client.chmod(0o700)
        env = dict(os.environ, PATH=f"{self.root}:/usr/bin", XDG_STATE_HOME=str(self.root),
                   HOME=str(self.root), DISPLAY="")
        cmd = [sys.executable, "-m", "profiler"]
        args = ["record", "493520", "--steam-root", str(self.steam), "--launch", "--no-gpu",
                "--proton", "10.0-4", "--options", "private-option", "--interval", "0.25",
                "--timeout", "6", "--post-menu", "0.5"]
        with subprocess.Popen(cmd + args, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as proc:
            run_dir = self.root / "proton-startup-profiler/493520"
            limit = time.monotonic() + 4
            while time.monotonic() < limit:
                samples = list(run_dir.glob("*/samples.jsonl"))
                if samples and samples[0].read_text().count("\n") >= 2:
                    break
                time.sleep(0.05)
            log = self.apps / "compatdata/493520/pfx/drive_c/users/steamuser/AppData/LocalLow/X/Y/Player.log"
            log.parent.mkdir(parents=True)
            log.write_text("Voice Starvation /home/private-name\n" + "Rundown\n" * 128 +
                           "MainMenu\n" * 22 + "PlayFab\n" * 2)
            stdout, stderr = proc.communicate("w\n\n", timeout=8)
            self.assertEqual(proc.returncode, 0, (stdout, stderr))
        directory = samples[0].parent
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        report = json.loads((directory / "report.json").read_text())
        self.assertEqual(report, analyze(directory))
        self.assertIsNotNone(report["marks_s"]["game_process"])
        self.assertIn("window_to_menu", report["phases_s"])
        self.assertEqual(report["events"]["unity.audio_starvation"], 1)
        self.assertIsNotNone(report["marks_s"]["menu_initialization"])
        self.assertEqual(report["marks_s"]["menu_interactive"], report["marks_s"]["menu"])
        self.assertGreaterEqual(report["phases_s"]["menu_interactive_to_collection_end"], 0.49)
        self.assertGreater(report["overhead"]["cpu_s"], 0)
        self.assertGreater(report["overhead"]["wchar"], 0)
        self.assertGreater(report["coverage"]["thread_io"], 0)
        self.assertIn("unity", report["log_sources"])
        self.assertEqual(report["window_source"], "manual")
        self.assertTrue(any(r["game_cpu"] is not None for r in report["timeline"]))
        html = (directory / "report.html").read_text()
        self.assertEqual(html, render(report))
        for field in ("private-name", "private-option", str(self.root), "GTFO.exe"):
            self.assertNotIn(field, html + json.dumps(report))
        second = self.root / "another-run"
        second.mkdir()
        meta = json.loads((directory / "meta.json").read_text())
        meta["proton"] = "alternate"
        meta["marks"]["menu"] += 2
        (second / "meta.json").write_text(json.dumps(meta))
        comparison = subprocess.check_output(cmd + ["compare", directory, second], env=env, text=True)
        self.assertIn("10.0-4", comparison)
        self.assertIn("alternate", comparison)
        self.assertIn("\t2.0\t", comparison)
