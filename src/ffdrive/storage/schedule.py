"""Automatic timed and fullness-triggered place scans that only propose, never auto-approving."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ffdrive.cleanup.propose import refresh_proposals
from ffdrive.core.catalogue import Catalogue
from ffdrive.core.readable import size
from ffdrive.processing.subclips import refresh_subclips
from ffdrive.storage.inventory import Inventory, PlaceRefused, ScanRunningError, UnknownPlaceError
from ffdrive.storage.relations import run_relations
from ffdrive.storage.scan import _walk, scan_place, why_not_scanned

FULL_GAP = timedelta(hours=1)
MEASURE_GAP = timedelta(minutes=10)


class ScheduleRefused(ValueError):
    """An automatic-scan setting is out of bounds."""


@dataclass(frozen=True)
class PlaceSchedule:
    name: str
    root: Path
    scan_every_hours: int | None
    size_limit_bytes: int | None
    scan_when_full_percent: int | None
    scanned_at: datetime | None
    measured_bytes: int | None
    measured_at: datetime | None
    last_auto_scan: str | None


@dataclass(frozen=True)
class Fullness:
    percent: float
    words: str


def place_schedules(catalogue: Catalogue) -> list[PlaceSchedule]:
    return [
        PlaceSchedule(name, Path(root), every, limit, full_pct, scanned_at, measured_bytes, measured_at, note)
        for name, root, every, limit, full_pct, scanned_at, measured_bytes, measured_at, note in Inventory(
            catalogue
        ).schedules()
    ]


def place_size(root: Path) -> int:
    return sum(st.st_size for _, st in _walk(root, []))


def set_schedule(
    catalogue: Catalogue,
    name: str,
    *,
    every_hours: int | None,
    size_limit_bytes: int | None,
    full_percent: int | None,
) -> PlaceSchedule:
    if every_hours is not None and every_hours < 1:
        raise ScheduleRefused("a timed scan needs at least 1 hour between scans")
    if full_percent is not None and not (1 <= full_percent <= 99):
        raise ScheduleRefused("a place counts as full from 1% to 99%")
    if size_limit_bytes is not None and size_limit_bytes < 1:
        raise ScheduleRefused("a storage limit is at least 1 byte")
    inventory = Inventory(catalogue)
    if not inventory.set_schedule(
        name,
        every_hours=every_hours,
        size_limit_bytes=size_limit_bytes,
        full_percent=full_percent,
    ):
        raise UnknownPlaceError(f"no place called '{name}'")
    if size_limit_bytes is not None:
        schedule = next(s for s in place_schedules(catalogue) if s.name == name)
        try:
            measured = place_size(schedule.root)
        except OSError:
            pass
        else:
            inventory.note_measure(name, measured, datetime.now(UTC))
    return next(s for s in place_schedules(catalogue) if s.name == name)


def fullness(schedule: PlaceSchedule) -> Fullness | None:
    if schedule.size_limit_bytes is not None:
        if schedule.measured_bytes is None:
            return None
        pct = schedule.measured_bytes / schedule.size_limit_bytes * 100
        return Fullness(pct, f"{pct:.0f}% of its {size(schedule.size_limit_bytes)} limit")
    if not schedule.root.is_dir():
        return None
    try:
        usage = shutil.disk_usage(schedule.root)
    except OSError:
        return None
    pct = usage.used / usage.total * 100 if usage.total > 0 else 0.0
    return Fullness(pct, f"{pct:.0f}% of its drive")


def due_because(schedule: PlaceSchedule, now: datetime, full: Fullness | None) -> str | None:
    since = None if schedule.scanned_at is None else now - schedule.scanned_at
    if schedule.scan_every_hours and (since is None or since >= timedelta(hours=schedule.scan_every_hours)):
        return f"its timed scan every {_hours(schedule.scan_every_hours)} was due"
    if (
        schedule.scan_when_full_percent is not None
        and full is not None
        and full.percent >= schedule.scan_when_full_percent
        and (since is None or since >= FULL_GAP)
    ):
        return f"it was at {full.words}, past {schedule.scan_when_full_percent}%"
    return None


def scan_due_places(catalogue: Catalogue, now: datetime) -> list[tuple[str, str]]:
    inventory = Inventory(catalogue)
    for schedule in place_schedules(catalogue):
        if (
            schedule.size_limit_bytes is not None
            and schedule.scan_when_full_percent is not None
            and (schedule.measured_at is None or now - schedule.measured_at >= MEASURE_GAP)
        ):
            try:
                measured = place_size(schedule.root)
            except OSError:
                continue
            inventory.note_measure(schedule.name, measured, now)

    noted: list[tuple[str, str]] = []
    scanned = False
    for schedule in place_schedules(catalogue):
        because = due_because(schedule, now, fullness(schedule))
        if because is None:
            continue
        when = f"{now.astimezone():%d %b %Y %H:%M}"
        try:
            report = scan_place(catalogue, schedule.root, name=schedule.name, quick=True)
        except ScanRunningError:
            continue
        except (PlaceRefused, OSError) as error:
            note = f"{when}: tried to scan because {because}, but {why_not_scanned(error)}"
        else:
            scanned = True
            refresh_subclips(catalogue)
            refresh_proposals(catalogue, now, unattended=True)
            inventory.note_measure(schedule.name, inventory.place_bytes(schedule.name), now)
            note = (
                f"{when}: scanned because {because}: {report.files} files, {report.new} new, "
                f"{report.changed} changed, {report.removed} removed, {report.unchanged} not saved since the last "
                "scan and not read again"
            )
        inventory.note_auto_scan(schedule.name, note)
        noted.append((schedule.name, note))
    if scanned:
        run_relations(catalogue, now)
    return noted


def _hours(hours: int) -> str:
    if hours % 24 == 0:
        days = hours // 24
        return "day" if days == 1 else f"{days} days"
    return "hour" if hours == 1 else f"{hours} hours"
