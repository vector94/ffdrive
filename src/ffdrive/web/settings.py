from __future__ import annotations

import getpass
import threading
from collections.abc import Callable, Iterator
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from pydantic import BaseModel

from ffdrive.cleanup.propose import refresh_proposals
from ffdrive.core.models import Rules
from ffdrive.db.catalogue import Catalogue
from ffdrive.db.connection import ConnectionLost, DatabaseUnavailable
from ffdrive.db.inventory import UnknownPlaceError
from ffdrive.db.rules import load_rules
from ffdrive.relations.access import AccessRefused, place_access, set_place_access
from ffdrive.relations.relations import run_relations
from ffdrive.storage.importance import AuditRefused, import_audit_log
from ffdrive.storage.rules import RulesRefused, save_rules
from ffdrive.storage.schedule import PlaceSchedule, ScheduleRefused, place_schedules, scan_due_places, set_schedule

LargeKind = Literal["recording", "pdf", "document", "image", "other"]


class SettingsBody(BaseModel):
    large_bytes: dict[LargeKind, int]
    leave_alone_from: float
    skip_rules: list[str]
    important_rules: list[str]


class SettingsReply(SettingsBody):
    changed_by: str | None
    changed_at: datetime | None


class AuditImportReply(BaseModel):
    lines: int
    recorded: int
    repeated: int
    unknown: int
    unknown_examples: list[str]


class AccessBody(BaseModel):
    viewers: list[str]


class AccessReply(AccessBody):
    name: str


class ScheduleBody(BaseModel):
    scan_every_hours: int | None
    scan_when_full_percent: int | None


class ScheduleReply(ScheduleBody):
    name: str
    root: str
    scanned_at: datetime | None
    last_auto_scan: str | None
    drive_full_percent: float | None


def settings_router(catalogue: Callable[[], Iterator[Catalogue]]) -> APIRouter:
    router = APIRouter(prefix="/api/settings")
    me = getpass.getuser()

    @router.get("", response_model=SettingsReply)
    def read(cat: Catalogue = Depends(catalogue)):
        return _settings_reply(load_rules(cat))

    @router.put("", response_model=SettingsReply)
    def save(body: SettingsBody, cat: Catalogue = Depends(catalogue)):
        now = datetime.now(UTC)
        try:
            saved = save_rules(cat, Rules(dict(body.large_bytes), body.leave_alone_from, tuple(body.skip_rules),
                                          tuple(body.important_rules)), me, now)
        except RulesRefused as refused:
            raise HTTPException(422, str(refused)) from None
        refresh_proposals(cat, now, saved)
        return _settings_reply(saved)

    @router.post("/access-log", response_model=AuditImportReply)
    def access_log(log: UploadFile, cat: Catalogue = Depends(catalogue)):
        try:
            text = log.file.read().decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HTTPException(400, "the log is not text in UTF-8; export it as a CSV file") from None
        try:
            report = import_audit_log(cat, text.splitlines())
        except AuditRefused as refused:
            raise HTTPException(422, str(refused)) from None
        refresh_proposals(cat, datetime.now(UTC))
        return asdict(report)

    @router.get("/access", response_model=list[AccessReply])
    def access(cat: Catalogue = Depends(catalogue)):
        return [{"name": name, "viewers": viewers} for name, viewers in place_access(cat)]

    @router.put("/access/{name:path}", response_model=AccessReply)
    def set_access(name: str, body: AccessBody, cat: Catalogue = Depends(catalogue)):
        try:
            return {"name": name, "viewers": set_place_access(cat, name, body.viewers)}
        except AccessRefused as refused:
            raise HTTPException(422, str(refused)) from None
        except UnknownPlaceError as unknown:
            raise HTTPException(404, str(unknown)) from None

    @router.get("/scans", response_model=list[ScheduleReply])
    def scans(cat: Catalogue = Depends(catalogue)):
        return [_schedule_reply(schedule) for schedule in place_schedules(cat)]

    @router.put("/scans/{name:path}", response_model=ScheduleReply)
    def schedule(name: str, body: ScheduleBody, cat: Catalogue = Depends(catalogue)):
        try:
            return _schedule_reply(set_schedule(cat, name, body.scan_every_hours, body.scan_when_full_percent))
        except ScheduleRefused as refused:
            raise HTTPException(422, str(refused)) from None
        except UnknownPlaceError as unknown:
            raise HTTPException(404, str(unknown)) from None

    return router


def _settings_reply(rules: Rules) -> dict:
    return {"large_bytes": rules.large_bytes, "leave_alone_from": rules.leave_alone_from,
            "skip_rules": list(rules.skip_rules), "important_rules": list(rules.important_rules),
            "changed_by": rules.changed_by, "changed_at": rules.changed_at}


def _schedule_reply(schedule: PlaceSchedule) -> dict:
    return {"name": schedule.name, "root": str(schedule.root), "scan_every_hours": schedule.scan_every_hours,
            "scan_when_full_percent": schedule.scan_when_full_percent, "scanned_at": schedule.scanned_at,
            "last_auto_scan": schedule.last_auto_scan, "drive_full_percent": schedule.drive_full_percent}


class AutoScanRunner:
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
            now = datetime.now(UTC)
            if scan_due_places(catalogue, now):
                run_relations(catalogue, now)
        except ConnectionLost:
            pass
        finally:
            catalogue.close()
