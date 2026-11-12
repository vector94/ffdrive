from __future__ import annotations

import getpass
import threading
from collections.abc import Callable, Iterator
from dataclasses import asdict
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from slimstore.catalogue import Catalogue
from slimstore.cleanup.carry import CleanupRefused, approve, cancel, decline, run_due
from slimstore.cleanup.marks import Mark, Marks
from slimstore.cleanup.propose import MarkRefused, admin_proposal, refresh_proposals
from slimstore.cleanup.stats import cleanup_stats
from slimstore.db import DatabaseUnavailable

Status = Literal["proposed", "approved", "done", "failed", "cancelled", "declined", "withdrawn"]


class MarkReply(BaseModel):
    """一个清理标记：对一个文件要做的事、为什么、做了以后的影响和省下的空间，以及它走到了哪一步。"""
    id: int
    path: str
    place_name: str
    action: Literal["delete", "downgrade"]
    level: Literal["A", "A'", "B"] | None
    target: int | None
    what: str  # 这件事用平常的话说，比如 "downgrade to level B, 720p"
    keep_path: str | None
    why: Literal["copy", "empty", "large", "unchanged", "admin"]
    reason: str
    effects: str
    freed_bytes: int
    freed_estimated: bool
    status: Status
    proposed_by: str
    proposed_at: datetime
    approved_by: str | None
    approved_at: datetime | None
    due_at: datetime | None
    finished_at: datetime | None
    outcome: str | None


class RefreshReply(BaseModel):
    added: int
    updated: int
    withdrawn: int


class MarkIds(BaseModel):
    ids: list[int]


class ApproveRequest(MarkIds):
    due_on: date | None = None  # 没有给时，删除等 7 天，降级等 30 天


class MarkRequest(BaseModel):
    path: str  # 扫描过的地点里的一个文件
    action: Literal["delete", "downgrade"]
    level: Literal["A", "A'", "B"] | None = None
    target: Literal[1440, 1080, 720, 480, 360] | None = None


class HistoryReply(BaseModel):
    at: datetime
    event: str
    by_whom: str
    detail: dict[str, Any]


class StageStatsReply(BaseModel):
    files: int
    freed_bytes: int
    freed_estimated: bool


class CleanupStatsReply(BaseModel):
    scanned_files: int
    before_bytes: int
    after_bytes: int
    files: int
    freed_bytes: int
    freed_estimated: bool
    saved_share: float
    proposed: StageStatsReply
    approved: StageStatsReply
    done: StageStatsReply


def cleanup_router(catalogue: Callable[[], Iterator[Catalogue]], data_dir: Path) -> APIRouter:
    """清理的 API。界面把提议默认全部选上；这里只做界面要求的事。"""
    router = APIRouter(prefix="/api/cleanup")
    me = getpass.getuser()

    @router.get("/stats", response_model=CleanupStatsReply)
    def stats(cat: Catalogue = Depends(catalogue)):
        return asdict(cleanup_stats(cat))

    @router.get("/marks", response_model=list[MarkReply])
    def marks(status: list[Status] | None = Query(None), cat: Catalogue = Depends(catalogue)):
        return [_reply(mark) for mark in Marks(cat).all(tuple(status) if status else None)]

    @router.get("/marks/{mark_id}/history", response_model=list[HistoryReply])
    def history(mark_id: int, cat: Catalogue = Depends(catalogue)):
        return [{"at": e.at, "event": e.event, "by_whom": e.by_whom, "detail": e.detail}
                for e in Marks(cat).history(mark_id)]

    @router.post("/propose", response_model=RefreshReply)
    def propose(cat: Catalogue = Depends(catalogue)):
        return refresh_proposals(cat, datetime.now(UTC))._asdict()

    @router.post("/marks", response_model=MarkReply)
    def mark(request: MarkRequest, cat: Catalogue = Depends(catalogue)):
        try:
            proposal = admin_proposal(cat, Path(request.path), request.action, request.level, request.target,
                                      datetime.now(UTC))
        except MarkRefused as refused:
            raise HTTPException(409, refused.reason) from None
        return _reply(Marks(cat).add(proposal, me))

    def changed(change, ids: list[int], cat: Catalogue) -> list[dict]:
        try:
            return [_reply(mark) for mark in change(cat, ids)]
        except CleanupRefused as refused:
            raise HTTPException(409, refused.reason) from None
        except KeyError as missing:
            raise HTTPException(404, f"no mark {missing.args[0]}") from None

    @router.post("/approve", response_model=list[MarkReply])
    def approve_marks(request: ApproveRequest, cat: Catalogue = Depends(catalogue)):
        due = datetime.combine(request.due_on, time(0), UTC) if request.due_on else None
        return changed(lambda c, ids: approve(c, ids, me, datetime.now(UTC), due), request.ids, cat)

    @router.post("/decline", response_model=list[MarkReply])
    def decline_marks(request: MarkIds, cat: Catalogue = Depends(catalogue)):
        return changed(lambda c, ids: decline(c, ids, me), request.ids, cat)

    @router.post("/cancel", response_model=list[MarkReply])
    def cancel_marks(request: MarkIds, cat: Catalogue = Depends(catalogue)):
        return changed(lambda c, ids: cancel(c, ids, me, datetime.now(UTC)), request.ids, cat)

    @router.post("/run", response_model=list[MarkReply])
    def run(cat: Catalogue = Depends(catalogue)):
        try:
            return [_reply(mark) for mark in run_due(cat, data_dir, datetime.now(UTC), me)]
        except CleanupRefused as refused:
            raise HTTPException(409, refused.reason) from None

    return router


def _reply(mark: Mark) -> dict:
    return {"id": mark.id, "path": str(mark.path), "place_name": mark.place_name, "action": mark.action,
            "level": mark.level, "target": mark.target, "what": mark.what,
            "keep_path": str(mark.keep_path) if mark.keep_path else None, "why": mark.why, "reason": mark.reason,
            "effects": mark.effects, "freed_bytes": mark.freed_bytes, "freed_estimated": mark.freed_estimated,
            "status": mark.status, "proposed_by": mark.proposed_by, "proposed_at": mark.proposed_at,
            "approved_by": mark.approved_by, "approved_at": mark.approved_at, "due_at": mark.due_at,
            "finished_at": mark.finished_at, "outcome": mark.outcome}


class CleanupRunner:
    """应用开着的时候，每隔 `every_s` 秒执行一次到了日期的标记。数据库连不上，或者另一个进程正在执行时，等下一次。"""

    def __init__(self, database_url: str, data_dir: Path, every_s: float):
        self.database_url, self.data_dir, self.every_s = database_url, data_dir, every_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="slimstore-cleanup", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    def _loop(self) -> None:
        while not self._stop.wait(self.every_s):
            self.run_once()

    def run_once(self) -> None:
        try:
            catalogue = Catalogue.connect(self.database_url)
        except DatabaseUnavailable:
            return
        try:
            run_due(catalogue, self.data_dir, datetime.now(UTC), getpass.getuser())
        except (CleanupRefused, psycopg.OperationalError):  # 另一个进程正在执行，或者数据库中途停了
            pass
        finally:
            catalogue.close()
