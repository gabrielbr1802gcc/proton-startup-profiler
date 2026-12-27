# Proton Startup Profiler

Measure the time from a Steam launch request to a responsive menu on Linux. The profiler links startup milestones to process and thread activity, resource pressure, NVIDIA telemetry and selected game log events. GTFO (App ID 493520) is the first diagnostic case.

The collector runs locally as the player. It has no telemetry, network client, daemon or Python package dependencies. Steam handles the game launch and its usual network activity. The profiler reads existing logs and Linux counters. It never edits Steam settings, game files, Proton prefixes or shader caches.

## Install

Use Python 3.10+ on Linux. The initial target is Fedora KDE with native Steam. Other distributions with procfs can use the same commands. Optional tools are `nvidia-smi` from the NVIDIA driver, `xprop` for X11/XWayland and `setfacl` from the Fedora `acl` package for local handoff.

```sh
git clone https://github.com/gabrielbr1802gcc/proton-startup-profiler.git
cd proton-startup-profiler
python3 -m profiler --version
```

Run commands from the checkout in the same desktop account and session as Steam. Keep the terminal open. The game should be closed and Steam ready.

## First GTFO capture

```sh
python3 -m profiler doctor 493520
python3 -m profiler record 493520 --launch --proton 10.0-4 --options baseline
```

1. Check the game directory, filesystem and whole disks shown for the Steam library, game and prefix. An inferred path can occur before first launch.
2. The second command requests `steam -applaunch 493520`. Keep existing launch settings for the baseline. The Proton and options arguments are private labels only.
3. The first matching active X11 window is recorded automatically when visible to the desktop probe. If needed, type **w** and press **Enter** in the terminal when the window appears. This replaces an automatic marker. On Wayland the manual marker may be necessary.
4. As soon as the menu responds to input, return to the terminal and press **Enter** once. The profiler records three more seconds by default, then writes reports and leaves the game running. Adjust this tail with `--post-menu SECONDS`. The overall timeout still applies.
5. Open the printed `report.html` locally. Inspect the longest intervals and their overlapping events in `report.json`. Ctrl+C or the default 420 s timeout produces a partial report when samples exist.

### Other games and libraries

```sh
python3 -m profiler doctor 12345 --steam-root /mnt/library
python3 -m profiler record 12345 --steam-root /mnt/library --exe Example.exe --timeout 600
```

Replace 12345 and the executable with the actual values. Without `--launch`, press Enter immediately before clicking Play. This mode also works when the Steam command is missing. Default discovery checks XDG data, native Steam, common symlinks, the Flatpak data directory, libraryfolders.vdf and app manifests. Pass the directory containing `steamapps` for a custom library. Container isolation may limit process visibility.

The collector matches same-UID processes using Steam App ID environment fields and follows descendants. It checks process names and the first argument for GTFO.exe or an explicit `--exe`. Otherwise it uses the install directory and Windows executable names, excluding common helpers. Specify `--exe` for launchers and multi-process titles. Short-lived processes between samples may be missed.

### Logs

The collector tails existing or newly created Unity Player.log files under the app's Proton LocalLow tree, legacy Unity output logs, DXVK d3d and dxgi logs in the game root and `~/steam-APPID.log`. Add other files explicitly, including Wine output routed to an existing Proton log or a custom game log.

```sh
python3 -m profiler record 493520 --launch --log wine=/path/to/wine.log --log game=/path/to/game.log
```

Supported sources are `unity`, `proton`, `wine`, `dxvk` and `game`. No verbose logging is enabled. Only recognized event categories and counts are retained. The parser starts at the existing end of file, detects common rotations and truncations, skips unwind noise and examines the first 2 KiB of each line. It reads up to 256 KiB per file per sample, keeping the newest chunk during bursts. A skipped chunk is flagged. Times reflect observation and may lag buffered writes. A line contributes to its first matching category. Counts are approximate.

## Read the evidence

The timeline uses Linux boot time relative to the request. Process milestones use kernel process birth ticks for the first identified app and game processes. A process may predate its executable after an exec. Active window time approximates presentation. The default interval is 1 s with an early sample at 0.25 s. Use `--interval 2` to reduce polling.

Three timestamps in `marks_s` distinguish the startup phases.

- `menu_initialization` records the first complete GTFO log burst with at least 128 Rundown, 22 menu and two PlayFab matches in a rolling window of three seconds or two sampling periods, whichever is longer. This empirical signature may change with game updates or log buffering. Other games and missing signatures return null.
- `menu_interactive` records the first manual Enter marker, including reaction and window switching time. The legacy `menu` field holds the same value.
- `collection_end` records the final sample. The tail allows delayed log writes to arrive. Reports include all samples through this point. Use the same endpoint across runs.

| Signal | Interpretation |
| --- | --- |
| App, game and thread CPU | 100% is one logical core. The Linux process leader may differ from the Unity main thread. JSON `activity` includes every observed task using per-run aliases. HTML highlights leaders, loading, blocked and I/O-active game threads. |
| Thread state and wait | R is runnable, S sleeping and D uninterruptible. Wait channels depend on kernel permissions. A sampled futex wait cannot identify the lock owner. |
| I/O and faults | App storage bytes and minor/major faults are interval deltas. Physical disk counters cover common Linux block devices system-wide. Cached reads may produce zero storage bytes. |
| Memory and PSI | RAM and swap values are KiB. Swap traffic is in pages. Pressure uses deltas of host PSI totals as percentages of elapsed time. |
| GPU | One persistent nvidia-smi process reports utilization, VRAM in MiB, clocks in MHz and temperature in °C across all clients. Readings include age. Use `--no-gpu` to avoid polling a sleeping GPU. |
| Shader activity | Compiler-like names and matching log lines are proxies. Unnamed driver workers may be invisible. |

Missing counters are null. App totals sum available deltas. New tasks need two observations. Candidate bottlenecks are ranked by the duration of consecutive samples meeting thresholds in `profiler/analysis.py`. A sampled wait is a snapshot. Its interval gives an estimate, with uncertainty at both boundaries.

### Storage and task attribution

The collector resolves symlinks, mount points, partitions, visible Btrfs members and stacked block devices through mountinfo and sysfs. The `storage` mapping is taken at startup. The profiler reads each distinct supported backing disk once per sample. Network mounts, containers, inaccessible devices and some virtual volumes can leave the mapping incomplete. Host-wide counters remain under `system`.

Each timeline row has a `disks` object keyed by kernel disk name. It uses deltas from `/sys/block/DEVICE/stat` and actual elapsed time. A missing baseline or counter reset omits that device interval. Both read and write fields use the following conventions.

| Field | Calculation and scope |
| --- | --- |
| `*_ios`, `*_kib` | Completions and transferred KiB. Kernel sectors count as 512 bytes. |
| `*_iops`, `*_kib_s` | Completions and KiB per elapsed second. |
| `*_await_ms`, `*_size_kib` | Request milliseconds and KiB divided by completions. Null when idle. Means hide outliers. |
| `queue_depth`, `in_flight` | Weighted I/O milliseconds divided by elapsed milliseconds, and instantaneous outstanding requests. |
| `busy_ms`, `busy_pct` | Kernel busy ticks in ms and their share of wall time. Parallel NVMe requests can overlap. Timing granularity affects short intervals. |

Whole-disk measurements include all clients and partitions. The `disk_overlap` summary counts intervals with completed reads and concurrent game waits. A D-state snapshot can have other causes. A futex observation does not reveal its owner. To check calculations independently, run `iostat -y -dxk DEVICE 1` from sysstat on the mapped disk. Compare aligned sample windows. Different start offsets and rounding can shift individual values. The profiler reads sysfs directly.

Process and thread records use `rchar` and `wchar` for logical bytes, and `read_bytes` and `write_bytes` for Linux storage accounting. Logical bytes include pipes and terminals. mmap, read-ahead, compression, caching and delayed writes can affect the relationship between these counters and disk transfers. Process counters may include reaped children. App totals use only deltas of live threads to avoid adding overlapping process data. Missing permissions and disappearing tasks can undercount traffic. Use `coverage` to check valid observations, including per-device sample counts, task I/O, known waits and GPU readings.

### Measurement cost

Each sample records synchronous probe wall time (`cost_ms`) and Python process CPU time (`probe_cpu_ms`) before serialization. The `overhead` summary measures Python CPU seconds and percentage of one core through the final sample flush, peak RSS in KiB, main-thread I/O and separate GPU helper CPU seconds when available. It excludes report generation and external window probe CPU. These metrics measure collector work. Measuring startup perturbation would require a separate control. The JSON `limitations` and HTML coverage section explain interpretation.

For GTFO, distinguish time before game creation, time to the window and time from the window to the menu. Align PreloadManager timeouts, asset, prefab, scene, datablock and rundown events with the busiest threads. Compare intervals with app reads, major faults and I/O pressure. Check CPU, compiler activity and VRAM over the same interval. Wwise starvation, DispatcherQueue, PlayFab and video messages can accompany other work. Their counts alone cannot establish the bottleneck. Investigate a specific overlapping interval before changing a setting.

## Compare and reanalyze

Each launch creates a new private directory under `$XDG_STATE_HOME/proton-startup-profiler/APPID/`, defaulting to `~/.local/state/proton-startup-profiler/APPID/`. A UTC timestamp and random suffix distinguish runs. Keep the same launch and marking method. Record the actual Proton version and a short non-sensitive label for existing settings. Change one variable per comparison and account for warm caches.

```sh
python3 -m profiler analyze /path/to/run-A
python3 -m profiler compare /path/to/run-A /path/to/run-B
python3 -m profiler compare /path/to/old/report.json /path/to/new/report.json
```

Compare accepts mixed run directories and standalone 0.1.0 or 0.2.0 JSON reports. It reconstructs the automatic marker from older event counts and lists separate initialization and interactive deltas against the first run. Private labels are available only from run directories. Analyze rebuilds JSON and HTML from local samples, including 0.1.0 runs. Legacy app I/O uses process totals (`legacy_processes`). New captures use `live_threads`. Use host disk counters for cross-version traffic comparisons. Historical per-device and per-thread counters cannot be recovered.

## Privacy and local handoff

Keep `meta.json` and `samples.jsonl` private. They contain labels, process and thread names, local identifiers and wait channels. Never put secrets in labels. Environment values, raw log text, window titles and command lines are excluded from the saved data.

The shareable reports use an allowlist of metrics, relative times, App ID, category names and anonymous identifiers. They omit local usernames, paths, launch labels, raw PIDs, device serials, filesystem UUIDs and absolute timestamps. Resource capacities, filesystem types, kernel disk names and game activity remain visible. Review before sharing. The repository ignores generated files by default.

To share only the sanitized JSON with a different local analyst account, replace `analyst` with that account name.

```sh
python3 -m profiler share /path/to/run-A --share-with analyst
```

You can also append `--share-with analyst` to `record`. A new private directory under `/var/tmp` grants that account traversal only and read-only access to a single regenerated JSON file via POSIX ACLs. Give the analyst the printed file path. The recipient needs access to the same filesystem. If ACL setup fails, local reports remain available. To revoke access, delete the exported copy and its empty directory. The collector needs no administrator privileges.

## Development

```sh
python3 -m unittest discover -s tests -v
```

Tests use synthetic Steam metadata, logs and a short Linux process. The CLI is in `profiler/__main__.py`. Collection uses `collect.py`, `steam.py`, `linux.py`, `sensors.py` and `events.py`. Analysis and rendering live in `analysis.py` and `report.py`. Releases follow semantic versioning. See [CHANGELOG.md](CHANGELOG.md) and the [MIT license](LICENSE).
