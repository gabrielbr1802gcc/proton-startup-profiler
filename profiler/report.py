"""Offline HTML with no scripts, remote assets or links to private data."""

import html
import json
from pathlib import Path

STYLE = """
:root{color-scheme:dark;font:15px system-ui;background:#10171c;color:#eaf1f3}
body{max-width:1440px;margin:3vw auto;padding:0 3vw}
h1{letter-spacing:-.04em}h2{margin-top:2em;color:#9cdede}
p{max-width:85ch;line-height:1.6;color:#b6cbd3}
section{overflow:auto;max-height:75vh;border:1px solid #30434a;border-radius:8px}
table{border-collapse:collapse;white-space:nowrap;width:100%;font:13px monospace}
th,td{text-align:left;padding:10px;border-bottom:1px solid #30434a}
th{position:sticky;top:0;background:#21323b;color:#aadfde}
tr:hover{background:#273c45}
meter{width:52px;margin-right:6px}
"""


def safe(value):
    return html.escape("—" if value is None else str(value))


def meter(value):
    if value is None:
        return "—"
    return f'<meter min="0" max="100" value="{safe(value)}"></meter>{safe(value)}'


def counts(data):
    return ", ".join(f"{k} ×{v}" for k, v in data.items())


def table(headers, rows):
    head = "".join(f"<th>{safe(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{v}</td>" for v in row) + "</tr>" for row in rows)
    return f"<section><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></section>"


def timeline_row(row):
    system = row["system"]
    gpu = " / ".join(f'#{g["index"]} {g["busy_pct"]}% · {g["vram_mb"]} MiB · '
                     f'{g["graphics_mhz"]} MHz · {g["temp_c"]} °C' for g in row["gpu"])
    return (safe(row["t"]), meter(row["leader_cpu"]), safe(row["leader_wait"]),
            safe(row["game_cpu"]), safe(row["app_cpu"]), safe(row["shader_cpu"]),
            safe(counts(row["states"])), safe(counts(row["events"])), safe(gpu or None),
            safe(row.get("rchar")), safe(row.get("wchar")),
            safe(row["read_bytes"]), safe(row["write_bytes"]), safe(row["major"]),
            safe(row["minor"]), meter(system["io_some_pct"]), meter(system["memory_some_pct"]),
            meter(system["cpu_some_pct"]), safe(system["MemAvailable"]),
            safe(system["SwapFree"]), safe(row["cost_ms"]), safe(row.get("probe_cpu_ms")))


def disk_rows(timeline):
    for row in timeline:
        for name, disk in row["disks"].items():
            values = [row["t"], name, row["states"].get("D", 0), row["waits"].get("storage", 0),
                      row["leader_wait"], disk["read_iops"], disk["read_kib_s"],
                      disk["read_await_ms"], disk["read_size_kib"], disk["write_iops"],
                      disk["write_kib_s"], disk["write_await_ms"], disk["write_size_kib"],
                      disk["queue_depth"], disk["in_flight"], disk["busy_ms"], disk["busy_pct"]]
            yield [safe(value) for value in values]


def task_rows(timeline):
    for row in timeline:
        for process in row["activity"]:
            if not process["game"]:
                continue
            for task in [process, *process["threads"]]:
                if (task.get("role") in ("worker", "compiler_candidate") and
                        task["state"] != "D" and task["wait"] != "storage" and
                        not task["read_bytes"] and not task["write_bytes"]):
                    continue
                values = [row["t"], process["id"], task.get("role", "process"), task["id"],
                          task.get("state"), task.get("wait"), task["cpu"], task["rchar"],
                          task["wchar"], task["read_bytes"], task["write_bytes"]]
                yield [safe(value) for value in values]


def diagnostics(report):
    coverage = report["coverage"]
    overhead = report["overhead"]
    samples = coverage["samples"]
    output = ["<h2>Storage and blocked threads</h2>"]
    for location, item in report["storage"].items():
        names = ", ".join(item["devices"]) or "unresolved"
        inferred = " (path missing, inferred from parent)" if item["inferred"] else ""
        output.append(f"<p>{safe(location)} · {safe(item['filesystem'])} · {safe(names)}{inferred}</p>")
    for name, observed in coverage["disks"].items():
        overlap = report["disk_overlap"][name]
        output.append(f"<p>{safe(name)} · {observed}/{samples} disk intervals available. "
                      f"Of {overlap['read_samples']} samples with reads, "
                      f"{overlap['blocked_samples']} coincided with a game D-state or storage wait, "
                      f"{overlap['preloader_storage']} with a preloader storage wait and "
                      f"{overlap['leader_sync_with_preloader_storage']} with that wait plus leader synchronization.</p>")
    if coverage["disks"]:
        output.append("<p>Whole-device statistics include other clients. Await is a mean for completed "
                      "requests. Queue depth is a time average. Busy time can overlap parallel requests. "
                      "D-state and wait channels are instantaneous samples.</p>")
        output.append(table(["Time s", "Disk", "D", "Storage waits", "Leader wait",
                             "R IOPS", "R KiB/s", "R await ms", "R KiB/op", "W IOPS",
                             "W KiB/s", "W await ms", "W KiB/op", "Queue", "In flight",
                             "Busy ms", "Busy %"], disk_rows(report["timeline"])))
    output.extend(["<h2>Game processes and selected threads</h2>",
                   "<p>Includes leaders, preloading, storage waits, D-state and physical I/O. "
                   "All observed tasks appear in JSON. Process counters may include reaped children. "
                   "Logical transfers include non-file I/O. Physical bytes are kernel accounting estimates.</p>",
                   table(["Time s", "Process", "Role", "ID", "State", "Wait", "CPU %",
                          "Logical R B", "Logical W B", "Storage R B", "Storage W B"],
                         task_rows(report["timeline"])),
                   "<h2>Coverage and collector cost</h2>",
                   f"<p>App I/O basis · {safe(report['app_io_basis'])}. "
                   f"Process I/O {coverage['process_io']}/{coverage['processes']} observations. "
                   f"Thread I/O {coverage['thread_io']}/{coverage['threads']}. "
                   f"Wait categories {coverage['wait_known']}/{coverage['sleeping']} non-running tasks. "
                   f"GPU {coverage['gpu']}/{samples}. Temperature {coverage['temperature']}/{samples}. "
                   f"Readable log sources · {safe(', '.join(report['log_sources']) or None)}.</p>",
                   "<p>GPU helper CPU is separate. These costs cannot quantify a change in game startup time.</p>",
                   table(overhead, [[safe(v) for v in overhead.values()]])])
    output.append("<details><summary>Precision and interpretation</summary>")
    output.extend(f"<p>{safe(note)}</p>" for note in report["limitations"].values())
    output.append("</details>")
    return output


def render(report):
    title = f'Steam App {report["app_id"]} · Startup profile'
    marks = report["marks_s"].copy()
    if "menu_interactive" in marks:
        marks.pop("menu", None)
    output = ['<!doctype html><html lang="en"><meta charset="utf-8">',
              '<meta name="viewport" content="width=device-width,initial-scale=1">',
              f"<title>{safe(title)}</title><style>{STYLE}</style><body>",
              f"<h1>{safe(title)}</h1>",
              f'<p>Request via {safe(report["request_source"])} · Window via '
              f'{safe(report["window_source"])} · Manual menu marker · '
              f'{safe(report["interval_s"])} s target interval</p>',
              table(marks, [[safe(v) for v in marks.values()]]),
              "<p>Times in seconds from request. Active window is a proxy for presentation.</p>"]
    if "coverage" in report:
        output.append("<p>Initialization uses a GTFO log pattern and may lag due to buffering. "
                      "Interactivity includes manual reaction time. End is the last sample.</p>")
        output.extend(diagnostics(report))
    output.extend(f"<p>⚠ {safe(message)}</p>" for message in report["warnings"])
    output.append("<h2>Candidate bottlenecks</h2>")
    output.append("<p>Ranked by longest consecutive observations. Durations estimate sampled "
                  "intervals. Concurrent events may reflect buffered writes. Device and pressure "
                  "metrics include other workloads. Correlation alone cannot establish cause.</p>")
    for item in report["findings"]:
        output.append(f'<p><strong>{safe(item["signal"])}</strong> · {item["start_s"]}–'
                      f'{item["end_s"]} s · {item["sampled_s"]} s total<br>'
                      f'{safe(item["evidence"])} {safe(counts(item["concurrent_events"]))}</p>')
    if not report["findings"]:
        output.append("<p>No threshold crossed.</p>")
    output.extend(["<h2>Log events</h2>", f'<p>{safe(counts(report["events"]) or "—")}</p>',
                   "<h2>Timeline</h2><p>100% CPU = one logical core. PSI shows host stall "
                   "percentages. I/O and faults are interval deltas. A dash indicates missing data.</p>",
                   table(["Time s", "Leader %", "Wait", "Game %", "App %", "Shader %", "States",
                          "Events", "GPU", "Logical R B", "Logical W B", "Read B", "Write B",
                          "Major", "Minor", "I/O PSI", "RAM PSI", "CPU PSI", "Available KiB",
                          "Free swap KiB", "Probe ms", "Probe CPU ms"],
                         map(timeline_row, report["timeline"])), "</body></html>"])
    return "\n".join(output)


def write_reports(directory, report):
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    (directory / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    (directory / "report.html").write_text(render(report))
