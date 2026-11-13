from __future__ import annotations

import csv
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from ffdrive.db import accesses as db
from ffdrive.db.catalogue import Catalogue
from ffdrive.db.inventory import Inventory

EDIT_HALF_LIFE_DAYS = 180
ACCESS_WINDOW = timedelta(days=21)
HALF_ACCESSES = 3
REOPEN_GAP = timedelta(minutes=10)
EXAMPLES = 5


class AuditRefused(ValueError):
    pass


@dataclass(frozen=True)
class AuditImport:
    lines: int
    recorded: int
    repeated: int
    unknown: int
    unknown_examples: list[str]


def importance_of(modified_at: datetime | None, accesses: int, now: datetime) -> float | None:
    if modified_at is None:
        return None
    days = max(0.0, (now - modified_at).total_seconds() / 86_400)
    edited = 0.5 ** (days / EDIT_HALF_LIFE_DAYS)
    opened = 1 - 0.5 ** (accesses / HALF_ACCESSES)
    return 1 - (1 - edited) * (1 - opened)


def recent_accesses(catalogue: Catalogue, now: datetime) -> dict[int, int]:
    return db.recent_accesses(catalogue, now - ACCESS_WINDOW, now)


def update_importance(catalogue: Catalogue, now: datetime) -> int:
    counts = recent_accesses(catalogue, now)
    inventory = Inventory(catalogue)
    changed = 0
    with catalogue.transaction():
        for file_id, modified_at, before in db.importance_inputs(catalogue):
            value = importance_of(modified_at, counts.get(file_id, 0), now)
            same = (value is None and before is None) or (
                value is not None and before is not None and abs(value - before) < 1e-6)
            if same:
                continue
            inventory.set_importance(file_id, value)
            changed += 1
    return changed


def record_access(catalogue: Catalogue, file_id: int, at: datetime, source: str, by_whom: str = "") -> bool:
    return db.record_access(catalogue, file_id, at, source, by_whom)


def record_opening(catalogue: Catalogue, content_id: int, by_whom: str, now: datetime) -> int:
    return db.record_opening(catalogue, content_id, by_whom, now, REOPEN_GAP)


def import_audit_log(catalogue: Catalogue, lines: Iterable[str]) -> AuditImport:
    reader = csv.DictReader(lines)
    if not {"path", "time"} <= set(reader.fieldnames or []):
        raise AuditRefused("the log needs a first line naming its columns, with path and time; user may be there too")
    files = db.scanned_paths(catalogue)
    found: list[tuple[int, datetime, str]] = []
    unknown: list[str] = []
    lines_read = 0
    for line in reader:
        lines_read += 1
        when = _time(line["time"], reader.line_num)
        path = (line["path"] or "").strip()
        if path in files:
            found.append((files[path], when, (line.get("user") or "").strip()))
        else:
            unknown.append(path)
    recorded = 0
    with catalogue.transaction():
        for file_id, when, user in found:
            recorded += record_access(catalogue, file_id, when, "audit", user)
    return AuditImport(lines_read, recorded, len(found) - recorded, len(unknown), unknown[:EXAMPLES])


def _time(value: str | None, number: int) -> datetime:
    try:
        when = datetime.fromisoformat((value or "").strip())
    except ValueError:
        raise AuditRefused(f"line {number}: '{value}' is not a time like 2026-11-03T09:15:00Z") from None
    if when.tzinfo is None:
        raise AuditRefused(f"line {number}: the time {value} has no time zone, such as Z or +01:00")
    return when
