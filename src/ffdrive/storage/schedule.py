from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from ffdrive.cleanup.propose import refresh_proposals
from ffdrive.db.catalogue import Catalogue
from ffdrive.db.inventory import Inventory, PlaceRefused, ScanRunningError, UnknownPlaceError
from ffdrive.storage.scan import scan_place, why_not_scanned

FULL_GAP = timedelta(hours=1)  # while a drive stays full, scan the same place at most once an hour


class ScheduleRefused(ValueError):
    pass


@dataclass(frozen=True)
class PlaceSchedule:
    name: str
    root: Path
    scan_every_hours: int | None
    scan_when_full_percent: int | None
    scanned_at: datetime | None
    last_auto_scan: str | None
    drive_full_percent: float | None  # None when the place's folder cannot be found


def place_schedules(catalogue: Catalogue) -> list[PlaceSchedule]:
    return [PlaceSchedule(name, Path(root), every, full, scanned_at, note, drive_full_percent(Path(root)))
            for name, root, every, full, scanned_at, note in Inventory(catalogue).schedules()]


def drive_full_percent(folder: Path) -> float | None:
    if not folder.is_dir():
        return None
    usage = shutil.disk_usage(folder)
    return (usage.total - usage.free) / usage.total * 100


def set_schedule(catalogue: Catalogue, name: str, every_hours: int | None, full_percent: int | None) -> PlaceSchedule:
    if every_hours is not None and every_hours <= 0:
        raise ScheduleRefused("a timed scan needs at least 1 hour between scans")
    if full_percent is not None and not 1 <= full_percent <= 99:
        raise ScheduleRefused("the drive limit is a share from 1% to 99%")
    if not Inventory(catalogue).set_schedule(name, every_hours, full_percent):
        raise UnknownPlaceError(f"no place called '{name}'")
    return next(schedule for schedule in place_schedules(catalogue) if schedule.name == name)


def due_because(schedule: PlaceSchedule, now: datetime) -> str | None:
    since = None if schedule.scanned_at is None else now - schedule.scanned_at
    if schedule.scan_every_hours and (since is None or since >= timedelta(hours=schedule.scan_every_hours)):
        return f"its timed scan every {_hours(schedule.scan_every_hours)} was due"
    if (schedule.scan_when_full_percent and schedule.drive_full_percent is not None
            and schedule.drive_full_percent >= schedule.scan_when_full_percent
            and (since is None or since >= FULL_GAP)):
        return (f"its drive was {schedule.drive_full_percent:.0f}% full, past the limit of "
                f"{schedule.scan_when_full_percent}%")
    return None


def scan_due_places(catalogue: Catalogue, now: datetime) -> list[tuple[str, str]]:
    noted: list[tuple[str, str]] = []
    for schedule in place_schedules(catalogue):
        because = due_because(schedule, now)
        if because is None:
            continue
        when = f"{now.astimezone():%d %b %Y %H:%M}"
        try:
            report = scan_place(catalogue, schedule.root, name=schedule.name)
        except ScanRunningError:
            continue
        except (PlaceRefused, OSError) as error:
            note = f"{when}: tried to scan because {because}, but {why_not_scanned(error)}"
        else:
            refresh_proposals(catalogue, now)
            note = (f"{when}: scanned because {because}: {report.files} files, {report.new} new, "
                    f"{report.changed} changed, {report.removed} removed")
        Inventory(catalogue).note_auto_scan(schedule.name, note)
        noted.append((schedule.name, note))
    return noted


def _hours(hours: int) -> str:
    if hours % 24 == 0:
        days = hours // 24
        return "day" if days == 1 else f"{days} days"
    return "hour" if hours == 1 else f"{hours} hours"
