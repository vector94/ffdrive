from __future__ import annotations

import getpass
import threading
from collections.abc import Callable, Iterator
from dataclasses import asdict
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ffdrive.engines.shrink.interface import Shrinker
from ffdrive.core.catalogue import Catalogue
from ffdrive.cleanup.bin import bin_days, held, held_bytes, restore, set_bin_days
from ffdrive.cleanup.carry import CleanupRefused, approve, cancel, decline, run_due
from ffdrive.cleanup.groups import proposal_groups
from ffdrive.cleanup.marks import Mark, Marks, describe
from ffdrive.cleanup.propose import MarkRefused, admin_proposal, change_mark, mark_choices, refresh_proposals
from ffdrive.cleanup.stats import cleanup_stats
from ffdrive.core.db import DatabaseUnavailable
from ffdrive.web.accounts import account_name

Status = Literal["proposed", "approved", "done", "failed", "cancelled", "declined", "withdrawn", "restored"]
Me = Annotated[str, Depends(account_name)]  # the admin signed in: clean-up records who did each step


class MarkReply(BaseModel):
    """A clean-up mark: what to do to a file and why, its effects and the space it frees, and how far it has got."""
    id: int
    path: str
    place_name: str
    action: Literal["delete", "downgrade"]
    level: Literal["A", "B", "C"] | None
    target: int | None
    what: str  # what it does in plain words, such as "shrink to 720p"; people never see the level's name
    keep_path: str | None
    size_bytes: int  # the file's size when it was marked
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
    changed_by: str | None  # the admin who changed this proposal, if one did
    changed_at: datetime | None


class ChoiceReply(BaseModel):
    """One thing a proposal can be changed to. Deleting the only copy is never among them (N1.1)."""
    action: Literal["delete", "downgrade"]
    level: Literal["A", "B", "C"] | None
    target: int | None
    what: str
    effects: str
    freed_bytes: int
    freed_estimated: bool
    current: bool  # this is what the proposal is now


class ChangeRequest(BaseModel):
    action: Literal["delete", "downgrade"]
    level: Literal["A", "B", "C"] | None = None
    target: Literal[1440, 1080, 720, 480, 360] | None = None  # not given when shrinking: shrink one size


class DuplicateProposalsReply(BaseModel):
    """A group of exact copies: the one kept, and the others, proposed for deletion."""
    keep_path: str
    keep_place: str | None  # None: the copy kept is no longer in a scanned place
    size_bytes: int
    files: int
    copies: list[MarkReply]
    freed_bytes: int


class ProposalsReply(BaseModel):
    """The marks still proposed, in three groups: duplicate groups (the largest first, and of the same size, the one
    with most copies first), downgrades (the largest file first) and empty files."""
    duplicates: list[DuplicateProposalsReply]
    downgrades: list[MarkReply]
    empty: list[MarkReply]


class RefreshReply(BaseModel):
    added: int
    updated: int
    withdrawn: int


class MarkIds(BaseModel):
    ids: list[int]


class ApproveRequest(MarkIds):
    due_on: date | None = None  # left out: a deletion waits 7 days, a downgrade 30


class MarkRequest(BaseModel):
    path: str  # a file in a scanned place
    action: Literal["delete", "downgrade"]
    level: Literal["A", "B", "C"] | None = None
    target: Literal[1440, 1080, 720, 480, 360] | None = None


class BinEntryReply(BaseModel):
    """A file waiting in the bin, where it can be restored until `keep_until`, when it is purged."""
    mark_id: int  # the mark that put it there
    kind: Literal["copy", "replaced"]  # a copy or an empty file, or an original replaced by a smaller version
    path: str  # where it was
    place_name: str
    size_bytes: int
    binned_at: datetime
    keep_until: datetime
    pointer_path: str | None  # the pointer to the copy kept, left in its place
    placed_path: str | None  # the smaller version put in its place


class BinDays(BaseModel):
    """How many days the bin keeps copies and empty files, and originals replaced by a smaller version."""
    copies: int
    replaced: int


class BinDaysRequest(BaseModel):
    copies: int | None = None  # left out: unchanged
    replaced: int | None = None


class BinReply(BaseModel):
    held_bytes: int  # the space the bin holds: none of it is free until its files are purged
    files: list[BinEntryReply]
    days: BinDays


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


def cleanup_router(catalogue: Callable[[], Iterator[Catalogue]], data_dir: Path,
                   shrink: Shrinker | None = None) -> APIRouter:
    """The clean-up API. The page selects every proposal by default; this only does what the page asks for. Each step
    is recorded as the admin signed in who took it."""
    router = APIRouter(prefix="/api/cleanup")

    @router.get("/stats", response_model=CleanupStatsReply)
    def stats(cat: Catalogue = Depends(catalogue)):
        return asdict(cleanup_stats(cat))

    @router.get("/marks", response_model=list[MarkReply])
    def marks(status: list[Status] | None = Query(None), cat: Catalogue = Depends(catalogue)):
        return [_reply(mark) for mark in Marks(cat).all(tuple(status) if status else None)]

    @router.get("/proposals", response_model=ProposalsReply)
    def proposals(cat: Catalogue = Depends(catalogue)):
        groups = proposal_groups(cat)
        return {"duplicates": [{"keep_path": str(group.keep_path), "keep_place": group.keep_place,
                                "size_bytes": group.size_bytes, "files": group.files,
                                "copies": [_reply(mark) for mark in group.copies], "freed_bytes": group.freed_bytes}
                               for group in groups.duplicates],
                "downgrades": [_reply(mark) for mark in groups.downgrades],
                "empty": [_reply(mark) for mark in groups.empty]}

    @router.get("/marks/{mark_id}/choices", response_model=list[ChoiceReply])
    def choices(mark_id: int, cat: Catalogue = Depends(catalogue)):
        try:
            mark, found = mark_choices(cat, mark_id)
        except MarkRefused as refused:
            raise HTTPException(409, refused.reason) from None
        except KeyError:
            raise HTTPException(404, f"no mark {mark_id}") from None
        return [{"action": p.action, "level": p.level, "target": p.target, "what": describe(p.action, p.level, p.target),
                 "effects": p.effects, "freed_bytes": p.freed_bytes, "freed_estimated": p.freed_estimated,
                 "current": (p.action, p.level, p.target) == (mark.action, mark.level, mark.target)}
                for p in found]

    @router.post("/marks/{mark_id}/change", response_model=MarkReply)
    def change(mark_id: int, request: ChangeRequest, me: Me, cat: Catalogue = Depends(catalogue)):
        try:
            return _reply(change_mark(cat, mark_id, request.action, request.level, request.target, me,
                                      datetime.now(UTC)))
        except MarkRefused as refused:
            raise HTTPException(409, refused.reason) from None
        except KeyError:
            raise HTTPException(404, f"no mark {mark_id}") from None

    @router.get("/marks/{mark_id}/history", response_model=list[HistoryReply])
    def history(mark_id: int, cat: Catalogue = Depends(catalogue)):
        return [{"at": e.at, "event": e.event, "by_whom": e.by_whom, "detail": e.detail}
                for e in Marks(cat).history(mark_id)]

    @router.post("/propose", response_model=RefreshReply)
    def propose(cat: Catalogue = Depends(catalogue)):
        return refresh_proposals(cat, datetime.now(UTC))._asdict()

    @router.post("/marks", response_model=MarkReply)
    def mark(request: MarkRequest, me: Me, cat: Catalogue = Depends(catalogue)):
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
    def approve_marks(request: ApproveRequest, me: Me, cat: Catalogue = Depends(catalogue)):
        due = datetime.combine(request.due_on, time(0), UTC) if request.due_on else None
        return changed(lambda c, ids: approve(c, ids, me, datetime.now(UTC), due), request.ids, cat)

    @router.post("/decline", response_model=list[MarkReply])
    def decline_marks(request: MarkIds, me: Me, cat: Catalogue = Depends(catalogue)):
        return changed(lambda c, ids: decline(c, ids, me), request.ids, cat)

    @router.post("/cancel", response_model=list[MarkReply])
    def cancel_marks(request: MarkIds, me: Me, cat: Catalogue = Depends(catalogue)):
        return changed(lambda c, ids: cancel(c, ids, me, datetime.now(UTC)), request.ids, cat)

    @router.get("/bin", response_model=BinReply)
    def bin_(cat: Catalogue = Depends(catalogue)):
        return {"held_bytes": held_bytes(cat), "days": bin_days(cat),
                "files": [{"mark_id": e.mark_id, "kind": e.kind, "path": str(e.path), "place_name": e.place_name,
                           "size_bytes": e.size_bytes, "binned_at": e.binned_at, "keep_until": e.keep_until,
                           "pointer_path": str(e.pointer_path) if e.pointer_path else None,
                           "placed_path": str(e.placed_path) if e.placed_path else None} for e in held(cat)]}

    @router.put("/bin/days", response_model=BinDays)
    def bin_days_(request: BinDaysRequest, cat: Catalogue = Depends(catalogue)):
        try:
            return set_bin_days(cat, copies=request.copies, replaced=request.replaced)
        except ValueError as wrong:
            raise HTTPException(422, str(wrong)) from None

    @router.post("/restore", response_model=list[MarkReply])
    def restore_marks(request: MarkIds, me: Me, cat: Catalogue = Depends(catalogue)):
        return changed(lambda c, ids: restore(c, ids, me, datetime.now(UTC)), request.ids, cat)

    @router.post("/run", response_model=list[MarkReply])
    def run(me: Me, cat: Catalogue = Depends(catalogue)):
        try:
            return [_reply(mark) for mark in run_due(cat, data_dir, datetime.now(UTC), me, shrink=shrink)]
        except CleanupRefused as refused:
            raise HTTPException(409, refused.reason) from None

    return router


def _reply(mark: Mark) -> dict:
    return {"id": mark.id, "path": str(mark.path), "place_name": mark.place_name, "action": mark.action,
            "level": mark.level, "target": mark.target, "what": mark.what,
            "keep_path": str(mark.keep_path) if mark.keep_path else None, "size_bytes": mark.size_bytes,
            "why": mark.why, "reason": mark.reason,
            "effects": mark.effects, "freed_bytes": mark.freed_bytes, "freed_estimated": mark.freed_estimated,
            "status": mark.status, "proposed_by": mark.proposed_by, "proposed_at": mark.proposed_at,
            "approved_by": mark.approved_by, "approved_at": mark.approved_at, "due_at": mark.due_at,
            "finished_at": mark.finished_at, "outcome": mark.outcome, "changed_by": mark.changed_by,
            "changed_at": mark.changed_at}


class CleanupRunner:
    """While the app runs, carries out the marks whose day has come, every `every_s` seconds. When the database
    cannot be reached, or another process is carrying them out, it waits for the next time."""

    def __init__(self, database_url: str, data_dir: Path, every_s: float, shrink: Shrinker | None = None):
        self.database_url, self.data_dir, self.every_s, self.shrink = database_url, data_dir, every_s, shrink
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="ffdrive-cleanup", daemon=True)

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
            run_due(catalogue, self.data_dir, datetime.now(UTC), getpass.getuser(), shrink=self.shrink)
        except (CleanupRefused, psycopg.OperationalError):  # another run is going on, or the database stopped midway
            pass
        finally:
            catalogue.close()
