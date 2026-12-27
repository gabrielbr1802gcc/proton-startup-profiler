"""Bounded incremental log reader. Only event codes and counts leave this module."""

import re
from collections import Counter
from pathlib import Path

SOURCES = ("unity", "proton", "wine", "dxvk", "game")
PATTERNS = {
    "preload_timeout": rb"preloadmanager.*(?:time.?out|timed out|block)|(?:time.?out|timed out|block).*preloadmanager",
    "audio_starvation": rb"voice starvation",
    "dispatcher": rb"windows\.system\.dispatcherqueue",
    "video_error": rb"(?:video|processorblt).*(?:error|fail|unsupported|not implemented)|(?:err:|error|fail).*video",
    "shader": rb"(?:compil|building).*(?:shader|pipeline)|(?:shader|pipeline).*compil",
    "dxvk": rb"\bdxvk\b",
    "playfab": rb"playfab",
    "asset": rb"assetbundle|load.*(?:asset|prefab)|prefab.*load",
    "scene": rb"load.*scene|scene.*load",
    "menu_reference": rb"main[ _]?menu",
    "rundown": rb"rundown",
    "datablock": rb"datablock",
    "wine_error": rb":err:",
    "proton": rb"^proton:",
    "unity": rb"initialize engine version|unityplayer",
    "exception": rb"exception:",
}
MATCH = [(key, re.compile(pattern)) for key, pattern in PATTERNS.items()]
BUDGET = 256 * 1024


class Tail:
    def __init__(self):
        self.inode = None
        self.offset = 0
        self.partial = b""
        self.anchor = b""

    def read(self, path, baseline=False, final=False):
        counts = Counter()
        with path.open("rb") as stream:
            stat = path.stat()
            if baseline:
                self.offset = stat.st_size
            elif self.inode != stat.st_ino or stat.st_size < self.offset:
                self.offset = 0
            elif self.anchor:
                stream.seek(self.offset - len(self.anchor))
                if stream.read(len(self.anchor)) != self.anchor:
                    self.offset = 0
            if not self.offset:
                self.partial = b""
            self.inode = stat.st_ino
            if stat.st_size - self.offset > BUDGET:
                self.offset = stat.st_size - BUDGET
                self.partial = b""
                counts["skipped_chunk"] += 1
            stream.seek(self.offset)
            chunk = stream.read(BUDGET) if not baseline else b""
            self.offset += len(chunk)
            stream.seek(max(0, self.offset - 64))
            self.anchor = stream.read(min(self.offset, 64))
        lines = (self.partial + chunk).split(b"\n")
        self.partial = b"" if final else lines.pop()[-4096:]
        for line in lines:
            # Fast path for large Wine backtraces.
            if b":unwind:" in line:
                continue
            text = line[:2048].lower()
            for key, pattern in MATCH:
                if pattern.search(text):
                    counts[key] += 1
                    break
        return counts


class Logs:
    def __init__(self, game, extra):
        self.game = game
        self.extra = extra
        self.tails = {}
        self.sources = set()
        self.poll(baseline=True)

    def poll(self, baseline=False, final=False):
        result = {}
        paths = {**{path: source for source, path in self.game.logs()}, **self.extra}
        for path, source in paths.items():
            try:
                if not path.is_file():
                    continue
                tail = self.tails.setdefault(path, Tail())
                counts = tail.read(path, baseline, final)
                self.sources.add(source)
            except OSError:
                counts = Counter(unreadable=1)
            for key, count in counts.items():
                name = f"{source}.{key}"
                result[name] = result.get(name, 0) + count
        return result


def log_argument(value):
    source, sep, path = value.partition("=")
    if not sep or not path or source not in SOURCES:
        raise ValueError("Expected SOURCE=PATH with source in " + ", ".join(SOURCES))
    return Path(path).expanduser().resolve(), source
