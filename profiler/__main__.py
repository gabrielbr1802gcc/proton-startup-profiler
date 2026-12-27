"""Command line entry point."""

import argparse
import json
import math
import os
import pwd
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import __version__
from .analysis import analyze
from .collect import collect
from .events import log_argument
from .milestones import comparison_marks
from .report import write_reports
from .steam import discover
from .storage import topology


def share(report, user):
    """Give one local account read access to one newly generated JSON file."""
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        raise ValueError("Unknown local user") from None
    if not uid or uid == os.getuid():
        raise ValueError("Choose a different non-root local account")
    directory = Path(tempfile.mkdtemp(prefix="startup-report-", dir="/var/tmp"))
    try:
        target = directory / "report.json"
        target.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
        subprocess.run(["setfacl", "-m", f"u:{uid}:r--", target], check=True)
        subprocess.run(["setfacl", "-m", f"u:{uid}:--x", directory], check=True)
    except BaseException:
        shutil.rmtree(directory)
        raise
    print(f"Read-only JSON for {user}: {target}")


def compare(paths):
    app = None
    print("App\tProton\tOptions\tProcess s\tWindow s\tInit s\tΔ init s\tMenu s\tΔ menu s\tEnd s\tRun")
    for index, path in enumerate(paths):
        if path.is_dir():
            meta = json.loads((path / "meta.json").read_text())
            document = meta
            if (path / "report.json").is_file():
                document = json.loads((path / "report.json").read_text())
            elif (path / "samples.jsonl").is_file():
                document = analyze(path)
        else:
            document = json.loads(path.read_text())
            meta = {"app_id": document["app_id"]}
        if app is not None and app != meta["app_id"]:
            raise ValueError("Comparison requires the same App ID.")
        app = meta["app_id"]
        marks = comparison_marks(document)
        menu = marks["menu_interactive"]
        init = marks["menu_initialization"]
        if index == 0:
            baseline, first_init = menu, init
        init_change = round(init - first_init, 3) if init is not None and first_init is not None else None
        change = round(menu - baseline, 3) if baseline is not None and menu is not None else None
        print(app, repr(meta.get("proton", "unknown")), repr(meta.get("options", "")),
              marks.get("game_process"), marks.get("window"), init, init_change, menu, change,
              marks.get("collection_end"), path.name, sep="\t")


def positive(value):
    number = float(value)
    if not math.isfinite(number) or number < 0.25:
        raise argparse.ArgumentTypeError("Expected at least 0.25 seconds.")
    return number


def post_menu(value):
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("Expected zero or more seconds.")
    return number


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="proton-startup-profiler")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="Check Steam and optional probes")
    run = commands.add_parser("record", help="Measure one startup")
    for cmd in (doctor, run):
        cmd.add_argument("app", type=int, help="Steam App ID")
        cmd.add_argument("--steam-root", type=Path, help="Directory containing steamapps")
    run.add_argument("--launch", action="store_true", help="Request startup via steam -applaunch")
    run.add_argument("--exe", help="Exact game executable basename")
    run.add_argument("--proton", default="unknown", help="Local Proton version label")
    run.add_argument("--options", default="", help="Local label for existing launch options")
    run.add_argument("--interval", type=positive, default=1.0)
    run.add_argument("--timeout", type=positive, default=420.0)
    run.add_argument("--post-menu", type=post_menu, default=3.0, metavar="SECONDS",
                     help="Keep recording for this long after Enter (default 3)")
    run.add_argument("--log", type=log_argument, action="append", default=[], metavar="SOURCE=PATH")
    run.add_argument("--no-gpu", action="store_true")
    rebuild = commands.add_parser("analyze", help="Rebuild reports from a run")
    rebuild.add_argument("directory", type=Path)
    export = commands.add_parser("share", help="Grant one local user read access to a new report")
    export.add_argument("directory", type=Path)
    for cmd in (run, export):
        cmd.add_argument("--share-with", metavar="USER", required=cmd == export)
    diff = commands.add_parser("compare", help="Compare local runs")
    diff.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "compare":
            if len(args.paths) < 2:
                parser.error("Provide at least two run directories")
            return compare(args.paths)
        if args.command in ("record", "doctor"):
            if args.app <= 0:
                parser.error("Expected a positive Steam App ID")
            game = discover(args.app, args.steam_root)
            if args.command == "doctor":
                print(f"Steam: {game.root}\nGame: {game.directory}\nPrefix: {game.prefix}")
                for name, item in topology(game).items():
                    print(f"{name}: {item}")
                for tool in ("steam", "nvidia-smi", "xprop", "setfacl", "iostat"):
                    print(f"{tool}: {shutil.which(tool) or 'missing'}")
                print("X11 display:", bool(os.getenv("DISPLAY")))
                print("Existing logs:", [kind for kind, path in game.logs() if path.is_file()])
                return
            if os.getuid() == 0:
                parser.error("Run as the Steam desktop user")
            directory = collect(game, args)
        else:
            directory = args.directory
        report = analyze(directory)
        if args.command != "share":
            write_reports(directory, report)
            print("Report:", directory / "report.html")
            print("Seconds:", report["marks_s"])
            for warning in report["warnings"]:
                print(warning)
        if getattr(args, "share_with", None):
            share(report, args.share_with)
    except (OSError, ValueError, EOFError, subprocess.CalledProcessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
