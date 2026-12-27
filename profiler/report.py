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
            safe(row["read_bytes"]), safe(row["write_bytes"]), safe(row["major"]),
            safe(row["minor"]), meter(system["io_some_pct"]), meter(system["memory_some_pct"]),
            meter(system["cpu_some_pct"]), safe(system["MemAvailable"]),
            safe(system["SwapFree"]), safe(row["cost_ms"]))


def render(report):
    title = f'Steam App {report["app_id"]} · Startup profile'
    output = ['<!doctype html><html lang="en"><meta charset="utf-8">',
              '<meta name="viewport" content="width=device-width,initial-scale=1">',
              f"<title>{safe(title)}</title><style>{STYLE}</style><body>",
              f"<h1>{safe(title)}</h1>",
              f'<p>Request via {safe(report["request_source"])} · Window via '
              f'{safe(report["window_source"])} · Manual menu marker · '
              f'{safe(report["interval_s"])} s target interval</p>',
              table(report["marks_s"], [[safe(v) for v in report["marks_s"].values()]]),
              "<p>Times in seconds from request. Active window is a proxy for presentation.</p>"]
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
                          "Events", "GPU", "Read B", "Write B", "Major", "Minor", "I/O PSI",
                          "RAM PSI", "CPU PSI", "Available KiB", "Free swap KiB", "Probe ms"],
                         map(timeline_row, report["timeline"])), "</body></html>"])
    return "\n".join(output)


def write_reports(directory, report):
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    (directory / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    (directory / "report.html").write_text(render(report))
