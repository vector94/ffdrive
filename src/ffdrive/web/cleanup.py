from __future__ import annotations

import getpass
import threading
from collections.abc import Callable, Iterator
from dataclasses import asdict
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ffdrive.engines.shrink.interface import Shrinker
from ffdrive.core.catalogue import Catalogue
from ffdrive.cleanup.bin import bin_days, held, held_bytes, restore, set_bin_days
from ffdrive.cleanup.carry import CleanupRefused, approve, cancel, decline, expedite, run_due
from ffdrive.cleanup.groups import proposal_groups
from ffdrive.cleanup.leaver import LeaverReport, leaver_report, leaver_targets, propose_leaver_cleanup
from ffdrive.cleanup.marks import Mark, Marks, describe
from ffdrive.cleanup.notices import keep_original, owner_notices
from ffdrive.cleanup.propose import (MarkRefused, admin_proposal, change_mark, copy_decisions, mark_choices,
                                     refresh_proposals)
from ffdrive.cleanup.compressed import compressed, compressed_in
from ffdrive.cleanup.precise import PutBackRefused, put_back
from ffdrive.cleanup.rules import cleanup_rules, important_files, mark_file_important
from ffdrive.extraction.rebuilt import prune_rebuilt
from ffdrive.storage.inventory import Inventory
from ffdrive.cleanup.stats import cleanup_stats
from ffdrive.core.db import DatabaseUnavailable
from ffdrive.web.accounts import account_name
from ffdrive.processing.subclips import refresh_subclips

Status = Literal["proposed", "approved", "done", "failed", "cancelled", "declined", "withdrawn", "restored"]
Me = Annotated[str, Depends(account_name)]  # the admin signed in: clean-up records who did each step


class MarkReply(BaseModel):
    """A clean-up mark: what to do to a file and why, its effects and the space it frees, and how far it has got."""
    id: int
    file_id: int | None  # None: its place was forgotten
    path: str
    place_name: str
    action: Literal["delete", "downgrade", "compress"]
    level: Literal["A", "B", "C"] | None
    target: int | None
    what: str  # what it does in plain words, such as "shrink to 720p"; people never see the level's name
    keep_path: str | None
    keep_offset_s: float | None = None
    keep_end_s: float | None = None
    size_bytes: int  # the file's size when it was marked
    why: Literal["copy", "subclip", "empty", "large", "unchanged", "admin", "leaver", "repeated", "all_copies"]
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
    ask_again_at: datetime | None = None


class ChoiceReply(BaseModel):
    """One thing a proposal can be changed to. Deleting the only copy is never among them (N1.1)."""
    action: Literal["delete", "downgrade", "compress"]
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
    keep_file_id: int | None  # the copy kept, shown with the others so the administrator may choose another
    keep_bytes: int
    keep_place: str | None  # None: the copy kept is no longer in a scanned place
    size_bytes: int
    files: int
    copies: list[MarkReply]
    freed_bytes: int


class ProposalsReply(BaseModel):
    """The marks still proposed: duplicate groups (the largest first, and of the same size, the one with most copies
    first), verified video sub-clips, downgrades (the largest file first) and empty files."""
    duplicates: list[DuplicateProposalsReply]
    subclips: list[MarkReply] = []
    downgrades: list[MarkReply]
    empty: list[MarkReply]
    repeated: list[MarkReply] = []  # precise compression: the largest saving first


class CompressedReply(BaseModel):
    """A file precise compression replaced by its flag file."""
    file_id: int
    path: str  # where the file was, and is put back to
    place_name: str
    flag_name: str
    size_bytes: int  # the original's
    flag_bytes: int
    compressed_at: datetime
    rebuild_problem: str | None  # why it cannot be rebuilt, as the last scan found; None: it can


class RefreshReply(BaseModel):
    added: int
    updated: int
    withdrawn: int


class MarkIds(BaseModel):
    ids: list[int]


class CopyDecision(BaseModel):
    """For one copy of a group of duplicates shown on the Clean-up page: whether the administrator keeps it."""
    file_id: int
    keep: bool


class ApproveRequest(MarkIds):
    due_on: date | None = None  # left out: a deletion waits 7 days, a downgrade 30
    now: bool = False  # True: due right now, so clean-up can carry them out at once
    copies: list[CopyDecision] = []  # every copy of the duplicate groups shown, and whether it is kept


class ApproveAndRunRequest(MarkIds):
    copies: list[CopyDecision] = []  # as for approving: applied, then carried out with the rest at once


class DeclineRequest(MarkIds):
    ask_again_days: int | None = Field(None, ge=1, le=3650)


class NoticeItemReply(BaseModel):
    mark_id: int
    path: str
    place_name: str
    action: Literal["delete", "downgrade", "compress"]
    what: str
    effects: str
    keep_path: str | None
    freed_bytes: int
    freed_estimated: bool
    status: Literal["proposed", "approved"]
    due_at: datetime | None


class OwnerNoticeReply(BaseModel):
    owner: str
    files: int
    downgrades: int
    deletions: int
    freed_bytes: int
    freed_estimated: bool
    earliest_due_at: datetime | None
    items: list[NoticeItemReply]
    message: str


class OwnerTargetReply(BaseModel):
    owner: str
    files: int
    bytes: int


class PlaceTargetReply(BaseModel):
    name: str
    kind: str
    files: int
    bytes: int


class LeaverTargetsReply(BaseModel):
    owners: list[OwnerTargetReply]
    places: list[PlaceTargetReply]


class LeaverSafeCopyReply(BaseModel):
    file_id: int
    path: str
    place_name: str
    size_bytes: int
    sha256: str | None
    keep_file_id: int | None
    keep_path: str | None
    keep_place: str | None
    reason: str
    already_marked: bool


class LeaverOnlyCopyReply(BaseModel):
    file_id: int
    path: str
    place_name: str
    size_bytes: int
    content_id: int | None
    in_library: bool
    important: bool


class LeaverUnreadableReply(BaseModel):
    file_id: int
    path: str
    place_name: str
    size_bytes: int
    note: str | None


class LeaverReportReply(BaseModel):
    owner: str | None
    place: str | None
    total_files: int
    total_bytes: int
    safe_to_remove: list[LeaverSafeCopyReply]
    safe_freed_bytes: int
    only_copies: list[LeaverOnlyCopyReply]
    only_copies_bytes: int
    unreadable: list[LeaverUnreadableReply]


class LeaverProposeRequest(BaseModel):
    owner: str | None = None
    place: str | None = None


class LeaverProposeReply(BaseModel):
    report: LeaverReportReply
    added: list[MarkReply]


class ImportantRequest(BaseModel):
    path: str
    important: bool = True
    note: str | None = None


class ImportantFileReply(BaseModel):
    file_id: int
    path: str
    place_name: str
    size_bytes: int
    owner: str | None
    important: bool
    important_note: str | None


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
        return {"duplicates": [{"keep_path": str(group.keep_path), "keep_file_id": group.keep_file_id,
                                "keep_bytes": group.keep_bytes, "keep_place": group.keep_place,
                                "size_bytes": group.size_bytes, "files": group.files,
                                "copies": [_reply(mark) for mark in group.copies], "freed_bytes": group.freed_bytes}
                               for group in groups.duplicates],
                "subclips": [_reply(mark) for mark in groups.subclips],
                "downgrades": [_reply(mark) for mark in groups.downgrades],
                "empty": [_reply(mark) for mark in groups.empty],
                "repeated": [_reply(mark) for mark in groups.repeated]}

    @router.get("/compressed", response_model=list[CompressedReply])
    def compressed_files(cat: Catalogue = Depends(catalogue)):
        """The files precise compression replaced, those that cannot be rebuilt first."""
        names = {place_id: name for name, place_id in Inventory(cat).place_ids().items()}
        kept = sorted(compressed_in(cat), key=lambda c: (c.rebuild_problem is None, str(c.path)))
        return [{"file_id": c.file_id, "path": str(c.path), "place_name": names.get(c.place_id, ""),
                 "flag_name": c.flag_path.name, "size_bytes": c.size_bytes, "flag_bytes": c.flag_bytes,
                 "compressed_at": c.compressed_at, "rebuild_problem": c.rebuild_problem} for c in kept]

    @router.post("/compressed/{file_id}/put-back", response_model=CompressedReply)
    def put_file_back(file_id: int, me: Me, cat: Catalogue = Depends(catalogue)):
        """Rebuild a compressed file in its place, for good, and remove its flag file."""
        kept = compressed(cat, file_id)
        if kept is None:
            raise HTTPException(404, f"no compressed file {file_id}")
        try:
            put_back(cat, file_id, me, datetime.now(UTC))
        except PutBackRefused as refused:
            raise HTTPException(409, str(refused)) from None
        names = {place_id: name for name, place_id in Inventory(cat).place_ids().items()}
        return {"file_id": file_id, "path": str(kept.path), "place_name": names.get(kept.place_id, ""),
                "flag_name": kept.flag_path.name, "size_bytes": kept.size_bytes, "flag_bytes": kept.flag_bytes,
                "compressed_at": kept.compressed_at, "rebuild_problem": None}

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
        refresh_subclips(cat)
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
        now = datetime.now(UTC)
        due = now if request.now else (datetime.combine(request.due_on, time(0), UTC) if request.due_on else None)
        try:  # the administrator's choices on the groups of duplicates are applied only now, as approved
            copies = copy_decisions(cat, {c.file_id: c.keep for c in request.copies}, me, now) \
                if request.copies else []
        except MarkRefused as refused:
            raise HTTPException(409, refused.reason) from None
        return changed(lambda c, ids: approve(c, ids, me, now, due), [*request.ids, *copies], cat)

    @router.post("/approve-and-run", response_model=list[MarkReply])
    def approve_and_run(request: ApproveAndRunRequest, me: Me, cat: Catalogue = Depends(catalogue)):
        now = datetime.now(UTC)
        try:
            copies = copy_decisions(cat, {c.file_id: c.keep for c in request.copies}, me, now) \
                if request.copies else []
        except MarkRefused as refused:
            raise HTTPException(409, refused.reason) from None
        changed(lambda c, ids: approve(c, ids, me, now, now), [*request.ids, *copies], cat)
        try:
            return [_reply(mark) for mark in run_due(cat, data_dir, now, me, shrink=shrink)]
        except CleanupRefused as refused:
            raise HTTPException(409, refused.reason) from None

    @router.post("/expedite", response_model=list[MarkReply])
    def expedite_marks(request: MarkIds, me: Me, cat: Catalogue = Depends(catalogue)):
        return changed(lambda c, ids: expedite(c, ids, me, datetime.now(UTC)), request.ids, cat)

    @router.get("/notices", response_model=list[OwnerNoticeReply])
    def notices(owner: str | None = Query(None), cat: Catalogue = Depends(catalogue)):
        return [
            {
                "owner": n.owner,
                "files": n.files,
                "downgrades": n.downgrades,
                "deletions": n.deletions,
                "freed_bytes": n.freed_bytes,
                "freed_estimated": n.freed_estimated,
                "earliest_due_at": n.earliest_due_at,
                "message": n.message,
                "items": [
                    {
                        "mark_id": i.mark_id,
                        "path": str(i.path),
                        "place_name": i.place_name,
                        "action": i.action,
                        "what": i.what,
                        "effects": i.effects,
                        "keep_path": str(i.keep_path) if i.keep_path else None,
                        "freed_bytes": i.freed_bytes,
                        "freed_estimated": i.freed_estimated,
                        "status": i.status,
                        "due_at": i.due_at,
                    }
                    for i in n.items
                ],
            }
            for n in owner_notices(cat, owner=owner)
        ]

    @router.post("/keep", response_model=list[MarkReply])
    def keep_marks(request: MarkIds, me: Me, cat: Catalogue = Depends(catalogue)):
        now = datetime.now(UTC)

        def _keep_all(c: Catalogue, ids: list[int]) -> list[Mark]:
            with c.transaction():
                return [keep_original(c, mark_id, me, now) for mark_id in ids]

        return changed(_keep_all, request.ids, cat)

    @router.get("/leaver/targets", response_model=LeaverTargetsReply)
    def leaver_targets_(cat: Catalogue = Depends(catalogue)):
        return asdict(leaver_targets(cat))

    @router.get("/leaver", response_model=LeaverReportReply)
    def leaver_(owner: str | None = Query(None), place: str | None = Query(None),
                cat: Catalogue = Depends(catalogue)):
        try:
            return _leaver_reply(leaver_report(cat, owner=owner, place=place))
        except ValueError as wrong:
            raise HTTPException(400, str(wrong)) from None

    @router.post("/leaver/propose", response_model=LeaverProposeReply)
    def leaver_propose_(request: LeaverProposeRequest, me: Me, cat: Catalogue = Depends(catalogue)):
        try:
            report, added = propose_leaver_cleanup(cat, owner=request.owner, place=request.place, by_whom=me)
        except ValueError as wrong:
            raise HTTPException(400, str(wrong)) from None
        return {"report": _leaver_reply(report), "added": [_reply(mark) for mark in added]}

    @router.get("/important", response_model=list[ImportantFileReply])
    def list_important_(cat: Catalogue = Depends(catalogue)):
        return [_important_reply(row) for row in important_files(cat)]

    @router.post("/important", response_model=ImportantFileReply)
    def set_important_(request: ImportantRequest, me: Me, cat: Catalogue = Depends(catalogue)):
        try:
            updated = mark_file_important(
                cat, Path(request.path), important=request.important, note=request.note, by_whom=me,
                now=datetime.now(UTC),
            )
        except MarkRefused as refused:
            raise HTTPException(409, refused.reason) from None
        return _important_reply(updated)

    @router.post("/decline", response_model=list[MarkReply])
    def decline_marks(request: DeclineRequest, me: Me, cat: Catalogue = Depends(catalogue)):
        later = datetime.now(UTC) + timedelta(days=request.ask_again_days) if request.ask_again_days else None
        return changed(lambda c, ids: decline(c, ids, me, ask_again_at=later), request.ids, cat)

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
    return {"id": mark.id, "file_id": mark.file_id, "path": str(mark.path), "place_name": mark.place_name,
            "action": mark.action,
            "level": mark.level, "target": mark.target, "what": mark.what,
            "keep_path": str(mark.keep_path) if mark.keep_path else None,
            "keep_offset_s": mark.keep_offset_s, "keep_end_s": mark.keep_end_s,
            "size_bytes": mark.size_bytes,
            "why": mark.why, "reason": mark.reason,
            "effects": mark.effects, "freed_bytes": mark.freed_bytes, "freed_estimated": mark.freed_estimated,
            "status": mark.status, "proposed_by": mark.proposed_by, "proposed_at": mark.proposed_at,
            "approved_by": mark.approved_by, "approved_at": mark.approved_at, "due_at": mark.due_at,
            "finished_at": mark.finished_at, "outcome": mark.outcome, "changed_by": mark.changed_by,
            "changed_at": mark.changed_at, "ask_again_at": mark.ask_again_at}


def _leaver_reply(report: LeaverReport) -> dict:
    return {
        "owner": report.owner,
        "place": report.place,
        "total_files": report.total_files,
        "total_bytes": report.total_bytes,
        "safe_freed_bytes": report.safe_freed_bytes,
        "only_copies_bytes": report.only_copies_bytes,
        "safe_to_remove": [
            {
                "file_id": s.file_id,
                "path": str(s.path),
                "place_name": s.place_name,
                "size_bytes": s.size_bytes,
                "sha256": s.sha256,
                "keep_file_id": s.keep_file_id,
                "keep_path": str(s.keep_path) if s.keep_path else None,
                "keep_place": s.keep_place,
                "reason": s.reason,
                "already_marked": s.already_marked,
            }
            for s in report.safe_to_remove
        ],
        "only_copies": [
            {
                "file_id": o.file_id,
                "path": str(o.path),
                "place_name": o.place_name,
                "size_bytes": o.size_bytes,
                "content_id": o.content_id,
                "in_library": o.in_library,
                "important": o.important,
            }
            for o in report.only_copies
        ],
        "unreadable": [
            {
                "file_id": u.file_id,
                "path": str(u.path),
                "place_name": u.place_name,
                "size_bytes": u.size_bytes,
                "note": u.note,
            }
            for u in report.unreadable
        ],
    }


def _important_reply(row) -> dict:
    return {
        "file_id": row.id,
        "path": str(row.path),
        "place_name": row.place_name,
        "size_bytes": row.size_bytes,
        "owner": row.owner,
        "important": row.important,
        "important_note": row.important_note,
    }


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
            prune_rebuilt(self.data_dir, cleanup_rules(catalogue).rebuilt_max_bytes)  # copies rebuilt for opening
        except (CleanupRefused, psycopg.OperationalError):  # another run is going on, or the database stopped midway
            pass
        finally:
            catalogue.close()
