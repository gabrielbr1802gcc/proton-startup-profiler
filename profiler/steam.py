"""Read Steam library metadata without using the Steam network API."""

import os
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Game:
    root: Path
    apps: Path
    directory: Path
    app: int

    @property
    def prefix(self):
        return self.apps / "compatdata" / str(self.app) / "pfx"

    def logs(self):
        yield "proton", Path.home() / f"steam-{self.app}.log"
        users = self.prefix / "drive_c/users"
        for path in users.glob("*/AppData/LocalLow/*/*/Player.log"):
            yield "unity", path
        for pattern in ("*_dxgi.log", "*_d3d*.log"):
            for path in self.directory.glob(pattern):
                yield "dxvk", path
        for path in self.directory.glob("*_Data/output_log.txt"):
            yield "unity", path


def pairs(path):
    try:
        data = path.read_text(errors="replace")
    except OSError:
        return []
    return re.findall(r'^\s*"([^"]+)"\s+"((?:\\.|[^"\\])*)"', data, re.M)


def roots():
    home = Path.home()
    data = Path(os.getenv("XDG_DATA_HOME", home / ".local/share"))
    yield data / "Steam"
    yield home / ".steam/steam"
    yield home / ".steam/root"
    yield home / ".steam/debian-installation"
    yield home / ".var/app/com.valvesoftware.Steam/.local/share/Steam"


def discover(app, root=None):
    seen = set()
    for candidate in [root] if root else roots():
        candidate = candidate.expanduser().resolve()
        if candidate in seen:
            continue
        seen.add(candidate)
        apps = candidate / "steamapps"
        libraries = [apps]
        for path in (apps / "libraryfolders.vdf", candidate / "config/libraryfolders.vdf"):
            for key, value in pairs(path):
                if (key.lower() == "path" or key.isdigit()) and value.startswith("/"):
                    libraries.append(Path(value.replace("\\\\", "\\")) / "steamapps")
        for library in dict.fromkeys(libraries):
            info = dict(pairs(library / f"appmanifest_{app}.acf"))
            folder = info.get("installdir")
            if folder and Path(folder).name == folder and folder != "..":
                return Game(candidate, library, library / "common" / folder, app)
    raise ValueError(f"No manifest for App {app}. Check --steam-root and the active user.")
