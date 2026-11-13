"""Automatic-scan schedules API and background runner."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.db import DatabaseUnavailable
from ffdrive.storage.inventory import UnknownPlaceError
from ffdrive.storage.schedule import (
    PlaceSchedule,
    ScheduleRefused,
    fullness,
    place_schedules,
    scan_due_places,
    set_schedule,
)


class ScheduleBody(BaseModel):
    scan_every_hours: int | None = None
    size_limit_bytes: int | None = None
    scan_when_full_percent: int | None = None


class ScheduleReply(BaseModel):
    name: str
    root: str
    scan_every_hours: int | None
    size_limit_bytes: int | None
    scan_when_full_percent: int | None
    scanned_at: datetime | None
    measured_bytes: int | None
    measured_at: datetime | None
    last_auto_scan: str | None
    full_percent: float | None
    fullness: str | None


def _schedule_reply(schedule: PlaceSchedule) -> dict:
    full = fullness(schedule)
    return {
        "name": schedule.name,
        "root": str(schedule.root),
        "scan_every_hours": schedule.scan_every_hours,
        "size_limit_bytes": schedule.size_limit_bytes,
        "scan_when_full_percent": schedule.scan_when_full_percent,
        "scanned_at": schedule.scanned_at,
        "measured_bytes": schedule.measured_bytes,
        "measured_at": schedule.measured_at,
        "last_auto_scan": schedule.last_auto_scan,
        "full_percent": full.percent if full is not None else None,
        "fullness": full.words if full is not None else None,
    }


def scans_router(catalogue: Callable[[], Iterator[Catalogue]]) -> APIRouter:
    router = APIRouter(prefix="/api/settings/scans")

    @router.get("", response_model=list[ScheduleReply])
    def get_scans(cat: Catalogue = Depends(catalogue)):
        return [_schedule_reply(schedule) for schedule in place_schedules(cat)]

    @router.put("/{name:path}", response_model=ScheduleReply)
    def put_scan(name: str, body: ScheduleBody, cat: Catalogue = Depends(catalogue)):
        try:
            saved = set_schedule(
                cat,
                name,
                every_hours=body.scan_every_hours,
                size_limit_bytes=body.size_limit_bytes,
                full_percent=body.scan_when_full_percent,
            )
        except ScheduleRefused as refused:
            raise HTTPException(422, str(refused)) from None
        except UnknownPlaceError as unknown:
            raise HTTPException(404, str(unknown)) from None
        return _schedule_reply(saved)

    return router


class AutoScanRunner:
    """Checks scanned places periodically and scans any whose schedule is due while processing is idle."""

    def __init__(self, database_url: str, every_s: float, may_scan: Callable[[], bool]):
        self.database_url, self.every_s, self.may_scan = database_url, every_s, may_scan
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="ffdrive-autoscan", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    def _loop(self) -> None:
        while not self._stop.wait(self.every_s):
            self.run_once()

    def run_once(self) -> None:
        if not self.may_scan():
            return
        try:
            catalogue = Catalogue.connect(self.database_url)
        except DatabaseUnavailable:
            return
        try:
            scan_due_places(catalogue, datetime.now(UTC))
        except psycopg.OperationalError:
            pass
        finally:
            catalogue.close()
