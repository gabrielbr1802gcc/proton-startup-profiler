"""Common startup markers for current captures and legacy JSON reports."""

from collections import Counter, deque

GTFO_MENU = {"unity.rundown": 128, "unity.menu_reference": 22, "unity.playfab": 2}


def initialization(app, timeline, interval):
    """Timestamp the first complete GTFO burst, including split log writes."""
    if app != 493520:
        return None
    window = max(3, 2 * interval)
    recent = deque()
    counts = Counter()
    for row in timeline:
        timestamp = row["t"]
        while recent and timestamp - recent[0][0] > window:
            counts.subtract(recent.popleft()[1])
        events = {k: row["events"].get(k, 0) for k in GTFO_MENU}
        counts.update(events)
        recent.append((timestamp, events))
        if all(counts[k] >= threshold for k, threshold in GTFO_MENU.items()):
            return timestamp
    return None


def comparison_marks(document):
    """Accept either metadata or a standalone 0.1/0.2 report."""
    marks = dict(document.get("marks_s", document.get("marks", {})))
    if "menu_initialization" not in marks:
        marks["menu_initialization"] = initialization(
            document["app_id"], document.get("timeline", []), document.get("interval_s", 1))
    if "menu_interactive" not in marks:
        marks["menu_interactive"] = marks.get("menu")
    if "collection_end" not in marks and document.get("timeline"):
        marks["collection_end"] = document["timeline"][-1]["t"]
    return marks
