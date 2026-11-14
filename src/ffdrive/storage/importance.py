"""File importance from edit age and recent openings (viewer and imported storage access logs)."""

from __future__ import annotations

import csv
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.models import PRESENT_STATES
from ffdrive.storage.inventory import Inventory

EDIT_HALF_LIFE_DAYS = 180
OPENING_WINDOW = timedelta(days=21)
HALF_OPENINGS = 3
REOPEN_GAP = timedelta(minutes=10)
EXAMPLES = 5


class AccessLogRefused(ValueError):
    """A storage access log cannot be imported; the message explains why for the admin."""


@dataclass(frozen=True)
class AccessLogImport:
    lines: int
    recorded: int
    repeated: int
    unknown: int
    unknown_examples: list[str]

    def summary(self) -> str:
        line_word = "line" if self.lines == 1 else "lines"
        opening_word = "opening" if self.recorded == 1 else "openings"
        text = f"Read {self.lines} {line_word}: {self.recorded} {opening_word} recorded, {self.repeated} already known"
        if self.unknown > 0:
            text += f", {self.unknown} for files not scanned"
            examples = [example for example in self.unknown_examples if example]
            if examples:
                text += f", such as {', '.join(examples)}"
        return text + "."


def importance_of(modified_at: datetime | None, openings: int, now: datetime) -> float | None:
    """Rate a file from 0 to 1 from when it was last changed and how often it was opened recently."""
    if modified_at is None:
        return None
    days = max(0.0, (now - modified_at).total_seconds() / 86_400)
    edited = 0.5 ** (days / EDIT_HALF_LIFE_DAYS)
    opened = 1 - 0.5 ** (openings / HALF_OPENINGS)
    return 1 - (1 - edited) * (1 - opened)


def update_importance(catalogue: Catalogue, now: datetime) -> int:
    """Update `files.importance` for present files in scanned places, returning how many changed."""
    counts = dict(
        catalogue.connection.execute(
            "SELECT file_id, count(*) FROM file_openings WHERE at > %s AND at <= %s GROUP BY file_id",
            (now - OPENING_WINDOW, now),
        ).fetchall()
    )
    rows = catalogue.connection.execute(
        "SELECT f.id, f.modified_at, f.importance FROM files f JOIN places p ON p.id = f.place_id "
        "WHERE p.kind <> 'app' AND f.state = ANY(%s)",
        (list(PRESENT_STATES),),
    ).fetchall()
    inventory = Inventory(catalogue)
    changed = 0
    with catalogue.transaction():
        for file_id, modified_at, before in rows:
            value = importance_of(modified_at, counts.get(file_id, 0), now)
            same = (value is None and before is None) or (
                value is not None and before is not None and abs(value - before) < 1e-6
            )
            if same:
                continue
            inventory.set_importance(file_id, value)
            changed += 1
    return changed


def record_opening(catalogue: Catalogue, content_id: int, now: datetime) -> int:
    """Record one `'viewer'` opening per active scanned copy of `content_id`, throttled to once per REOPEN_GAP."""
    return catalogue.connection.execute(
        "INSERT INTO file_openings (file_id, at, source) "
        "SELECT f.id, %s, 'viewer' FROM files f JOIN places p ON p.id = f.place_id "
        "WHERE f.content_id = %s AND p.kind <> 'app' AND f.state IN ('active', 'compressed') AND NOT EXISTS ("
        "  SELECT 1 FROM file_openings o WHERE o.file_id = f.id AND o.source = 'viewer' AND o.at > %s"
        ") ON CONFLICT DO NOTHING",
        (now, content_id, now - REOPEN_GAP),
    ).rowcount


def record_file_opening(catalogue: Catalogue, file_id: int, now: datetime) -> int:
    """Record one `'viewer'` opening of this file only, such as a download from the Search map, which opens this copy
    and never its copies elsewhere; throttled to once per REOPEN_GAP."""
    return catalogue.connection.execute(
        "INSERT INTO file_openings (file_id, at, source) SELECT %s, %s, 'viewer' WHERE NOT EXISTS ("
        "  SELECT 1 FROM file_openings o WHERE o.file_id = %s AND o.source = 'viewer' AND o.at > %s"
        ") ON CONFLICT DO NOTHING",
        (file_id, now, file_id, now - REOPEN_GAP),
    ).rowcount


def import_access_log(catalogue: Catalogue, lines: Iterable[str]) -> AccessLogImport:
    """Validate every CSV row first, then record openings for present scanned files in one transaction."""
    reader = csv.DictReader(lines)
    if not {"path", "time"} <= set(reader.fieldnames or []):
        raise AccessLogRefused("the log needs a first line naming its columns, with path and time; user may be there too")
    files = dict(
        catalogue.connection.execute(
            "SELECT f.path, f.id FROM files f JOIN places p ON p.id = f.place_id "
            "WHERE p.kind <> 'app' AND f.state = ANY(%s)",
            (list(PRESENT_STATES),),
        ).fetchall()
    )
    found: list[tuple[int, datetime]] = []
    unknown: list[str] = []
    lines_read = 0
    for line in reader:
        lines_read += 1
        when = _time(line.get("time"), reader.line_num)
        path = (line.get("path") or "").strip()
        if path in files:
            found.append((files[path], when))
        else:
            unknown.append(path)
    recorded = 0
    with catalogue.transaction():
        for file_id, when in found:
            recorded += catalogue.connection.execute(
                "INSERT INTO file_openings (file_id, at, source) VALUES (%s, %s, 'access_log') ON CONFLICT DO NOTHING",
                (file_id, when),
            ).rowcount
    examples = list(dict.fromkeys(p for p in unknown if p))[:EXAMPLES]
    return AccessLogImport(lines_read, recorded, len(found) - recorded, len(unknown), examples)


def _time(value: str | None, number: int) -> datetime:
    try:
        when = datetime.fromisoformat((value or "").strip())
    except ValueError:
        raise AccessLogRefused(f"line {number}: '{value}' is not a time like 2026-11-03T09:15:00Z") from None
    if when.tzinfo is None:
        raise AccessLogRefused(f"line {number}: the time {value} has no time zone, such as Z or +01:00")
    return when
