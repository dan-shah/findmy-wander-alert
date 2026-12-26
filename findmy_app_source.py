"""Location source that reads the row the Find My app shows for the tag.

macOS 27.3.1 stopped giving non-Apple programs the sign-in headers that
findmy_source.py needs. Find My itself still works, so FindMyReader.app copies
the text of its window and this module parses it, e.g.

    Dad Tracker · 2.2 mi · Main Rd, Springfield · 6 min. ago · Shared with ...

There are no coordinates: only a distance from THIS Mac (0.1 mi steps), a
street or town, and an age. "Home" means the distance matches the residence's
and the street is one of its known labels. The Mac must therefore stay put.
Known gap: another spot in the same town at about the same distance from the
Mac still looks like home.

Find My pauses ("· Paused ·") after a few minutes in the background, so each
read may bring it to the front for a few seconds.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from incident import Fix

READER_APP = Path(__file__).resolve().parent / "findmy_reader" / "FindMyReader.app"
FROZEN_AFTER_READS = 4
_UNITS = {"min": 60, "minute": 60, "minutes": 60, "hr": 3600, "hour": 3600, "hours": 3600,
          "day": 86400, "days": 86400}


class FindMyAppError(RuntimeError):
    pass


@dataclass(frozen=True)
class Row:
    distance_mi: float | None
    place: str
    age_min_s: float      # the age text is rounded, so the report is
    age_max_s: float      # somewhere between these two ages
    raw: str


def is_paused_row(desc: str) -> bool:
    return any(p.strip().lower() == "paused" for p in _clean(desc).split("·")[1:])


def _front_app() -> str:
    """Bundle ID of the app in front, or ''."""
    def ask(*args: str) -> str:
        return subprocess.run(["/usr/bin/lsappinfo", *args], capture_output=True,
                              text=True, timeout=10).stdout.strip()
    m = re.search(r'"?bundleid"?\s*=\s*"([^"]+)"', ask("info", "-only", "bundleid", ask("front")),
                  re.IGNORECASE)
    return m.group(1) if m else ""


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\u00a0", " ").replace("\u202f", " ")).strip()


def parse_age(text: str) -> tuple[float, float] | None:
    t = _clean(text).lower().replace(".", "")
    if t in ("now", "just now"):
        return 0.0, 60.0
    if t == "yesterday":
        return 86400.0 / 24, 2 * 86400.0
    m = re.fullmatch(r"(\d+) (\w+) ago", t)
    if not m or m.group(2) not in _UNITS:
        return None
    unit = _UNITS[m.group(2)]
    return int(m.group(1)) * unit, (int(m.group(1)) + 1) * unit


def _parse_distance(text: str) -> float | None:
    m = re.fullmatch(r"([\d,]+(?:\.\d+)?) (mi|ft)", _clean(text).lower())
    if not m:
        return None
    value = float(m.group(1).replace(",", ""))
    return value / 5280 if m.group(2) == "ft" else value


def parse_row(desc: str) -> Row | None:
    """None if Find My has no location for the item; raises if unreadable."""
    raw = _clean(desc)
    parts = [p.strip() for p in raw.split("·")][1:]
    if any("no location" in p.lower() for p in parts):
        return None
    for i, part in enumerate(parts):
        age = parse_age(part)
        if age is None:
            continue
        before = parts[:i]
        distance = _parse_distance(before[0]) if before else None
        if before and (distance is not None or before[0].lower() == "nearby"):
            before = before[1:]
        if len(before) != 1:
            break
        return Row(distance, before[0], age[0], age[1], raw)
    raise FindMyAppError(f"could not understand Find My's text: {raw[:80]!r}")


def find_row(nodes: list[dict], item_name: str) -> str:
    rows = [n["desc"] for n in nodes if n.get("id") == "ListEntityRow" and n.get("desc")
            and _clean(n["desc"].split("·")[0]) == item_name]
    if len(rows) != 1:
        raise FindMyAppError(
            f"{len(rows)} items named {item_name!r} on screen; "
            "leave the Find My window open on the Items tab")
    return rows[0]


def zone_for(row: Row, home_mi: float, tolerance_mi: float,
             home_places: tuple[str, ...], vague_places: tuple[str, ...]) -> str:
    place = row.place.lower()
    known = place in (p.lower() for p in home_places + vague_places)
    if not known:
        return "away"
    if row.distance_mi is None:
        return "uncertain"
    if abs(row.distance_mi - home_mi) > tolerance_mi + 1e-6:
        return "away"
    # A town name alone fits home but doesn't prove it.
    return "home" if place in (p.lower() for p in home_places) else "uncertain"


def keep_screen_on() -> subprocess.Popen:
    """Stop the display sleeping (and so the Mac locking itself) for as long
    as this process runs; a locked Mac hides Find My. Locking by hand still works."""
    return subprocess.Popen(["/usr/bin/caffeinate", "-d", "-i", "-w", str(os.getpid())])


class FindMyAppSource:
    def __init__(self, item_name: str, home_mi: float, tolerance_mi: float,
                 home_places: tuple[str, ...], vague_places: tuple[str, ...], out_file: Path):
        self.item_name, self.home_mi, self.tolerance_mi = item_name, home_mi, tolerance_mi
        self.home_places, self.vague_places, self.out_file = home_places, vague_places, out_file
        self._prev: Fix | None = None
        self._last_raw, self._same_raw = "", 0

    def _run_reader(self) -> bool:
        """Launch the reader once; True if it wrote its output."""
        self.out_file.unlink(missing_ok=True)
        try:
            # -n: a fresh copy, in case the previous one is still exiting.
            subprocess.run(["/usr/bin/open", "-n", "-g", "-W", "-a", str(READER_APP),
                            "--args", str(self.out_file)], capture_output=True, timeout=45)
        except subprocess.TimeoutExpired:
            return False
        for _ in range(10):               # `open -W` can return before the app is done
            if self.out_file.exists():
                return True
            time.sleep(0.5)
        return False

    def _read_screen(self) -> list[dict]:
        if not any(self._run_reader() for _ in range(3)):
            raise FindMyAppError("FindMyReader wrote no output")
        doc = json.loads(self.out_file.read_text())
        self.out_file.unlink(missing_ok=True)   # it lists other people's items too
        if doc["status"] in ("findmy_not_running", "findmy_no_window"):
            subprocess.run(["/usr/bin/open", "-g", "-a", "FindMy"], capture_output=True)
            raise FindMyAppError("Find My was closed; reopening it")
        if doc["status"] == "no_accessibility_permission":
            raise FindMyAppError("FindMyReader lost its permission in System Settings > Privacy & "
                                 "Security > System & App Protection Override")
        if doc["status"] != "ok":
            raise FindMyAppError(f"FindMyReader: {doc['status']}")
        if not any(n.get("id") == "ListEntityRow" for n in doc["nodes"]) \
                and _front_app() == "com.apple.loginwindow":
            raise FindMyAppError("the Mac is locked, which hides Find My. Unlock it")
        return doc["nodes"]

    def _read_row(self) -> Row | None:
        desc = find_row(self._read_screen(), self.item_name)
        if is_paused_row(desc):
            previous = _front_app()
            subprocess.run(["/usr/bin/open", "-a", "FindMy"], capture_output=True, timeout=30)
            try:
                for _ in range(3):
                    time.sleep(8)
                    desc = find_row(self._read_screen(), self.item_name)
                    if not is_paused_row(desc):
                        break
                else:
                    raise FindMyAppError("Find My stays paused (is the Mac's screen locked?)")
            finally:
                if previous and previous != "com.apple.findmy":
                    subprocess.run(["/usr/bin/open", "-b", previous], capture_output=True, timeout=30)
        return parse_row(desc)

    def fetch_raw(self) -> dict:
        row = self._read_row()
        return row.__dict__ if row else {}

    def latest_fix(self) -> Fix | None:
        row = self._read_row()
        return self.fix_from_row(row, time.time()) if row else None

    def fix_from_row(self, row: Row, now: float) -> Fix:
        # Ages in minutes must change between reads. If they don't, the window
        # is frozen and old text would otherwise pass for a fresh location.
        self._same_raw = self._same_raw + 1 if row.raw == self._last_raw else 1
        self._last_raw = row.raw
        if row.age_max_s <= 3600 and self._same_raw >= FROZEN_AFTER_READS:
            raise FindMyAppError("Find My's text has stopped updating; quit and reopen Find My")

        zone = zone_for(row, self.home_mi, self.tolerance_mi, self.home_places, self.vague_places)
        ts = now - row.age_min_s
        prev = self._prev
        # Same report seen again: keep its original time so that one report
        # can't count twice toward "away".
        if prev and now - row.age_max_s - 30 <= prev.ts <= ts + 30:
            ts = prev.ts
            if zone == "uncertain":       # label merely got vaguer
                return prev
            if zone != prev.zone:         # label got more specific
                ts += 0.001
        distance = f"{row.distance_mi:.1f} mi from the Mac" if row.distance_mi is not None else ""
        self._prev = Fix(lat=None, lon=None, ts=ts, place=row.place, zone=zone, detail=distance)
        return self._prev
