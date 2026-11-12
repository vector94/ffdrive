from __future__ import annotations

import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from ffdrive.catalogue import Catalogue
from ffdrive.cleanup.marks import REPLACING, Mark, Marks
from ffdrive.cleanup.media import CannotDowngrade, place_package, smaller_pdf, smaller_picture, smaller_video
from ffdrive.cleanup.propose import ONLY_COPY, checked_package, deletes_only_copy
from ffdrive.content import content_fingerprint
from ffdrive.inventory import Inventory
from ffdrive.kinds import content_kind
from ffdrive.probe import sha256_of
from ffdrive.readable import size

DEFAULT_WAIT = {"delete": timedelta(days=7), "downgrade": timedelta(days=30)}  # 批准到执行之间默认等多久


class CleanupRefused(Exception):
    """一个标记现在不能批准、拒绝或取消，或者另一个进程正在执行清理。`reason` 是给人看的原因。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def approve(catalogue: Catalogue, ids: list[int], by_whom: str, now: datetime,
            due_at: datetime | None = None) -> list[Mark]:
    """批准这些提议，到 `due_at` 执行；没有给日期时，删除等 7 天，降级等 30 天。全部批准，或者一个都不批准。"""
    return _change(catalogue, ids, "proposed", "approved", by_whom, lambda mark: {
        "approved_by": by_whom, "approved_at": now, "due_at": due_at or now + DEFAULT_WAIT[mark.action]})


def decline(catalogue: Catalogue, ids: list[int], by_whom: str) -> list[Mark]:
    """拒绝这些提议；同一个内容的同一件事以后不再提出。"""
    return _change(catalogue, ids, "proposed", "declined", by_whom, lambda mark: {})


def cancel(catalogue: Catalogue, ids: list[int], by_whom: str, now: datetime) -> list[Mark]:
    """在执行以前取消已经批准的标记。"""
    return _change(catalogue, ids, "approved", "cancelled", by_whom, lambda mark: {"finished_at": now})


def _change(catalogue: Catalogue, ids: list[int], from_status: str, to_status: str, by_whom: str, fields) -> list[Mark]:
    marks = Marks(catalogue)
    with catalogue.transaction():
        for mark_id in ids:
            mark = marks.get(mark_id)
            if mark.status != from_status:
                raise CleanupRefused(f"mark {mark_id} is {mark.status}; only a {from_status} mark can be {to_status}")
            if to_status == "approved" and deletes_only_copy(mark):  # N1.1; only a mark from before the rule can
                raise CleanupRefused(f"mark {mark_id} would delete the only copy of {mark.path.name}: ffdrive never "
                                     "deletes the only copy")
            changes = fields(mark)
            marks.set_status(mark_id, to_status, by_whom,
                             {key: str(value) for key, value in changes.items() if key == "due_at"}, **changes)
    return [marks.get(mark_id) for mark_id in ids]


def run_due(catalogue: Catalogue, data_dir: Path, now: datetime, by_whom: str) -> list[Mark]:
    """执行每个已经批准、到了日期的标记，日期早的先做。每个标记先再检查一次（N1.1、N1.6），通不过就记为失败，文件
    不动。执行以后不能撤回：没有隔离区。同一时间只有一个进程执行清理。"""
    marks = Marks(catalogue)
    if not marks.take_run_lock():
        raise CleanupRefused("a clean-up run is already going on")
    try:
        done = []
        for mark in marks.due(now):
            marks.note(mark.id, "started", by_whom, {})
            try:
                outcome = _carry_out(catalogue, mark, Path(data_dir).resolve())
            except CannotDowngrade as refused:
                marks.set_status(mark.id, "failed", by_whom, {"reason": refused.reason}, finished_at=now,
                                 outcome=refused.reason)
            else:
                actual = ({"freed_bytes": outcome["freed_bytes"], "freed_estimated": False}
                          if "freed_bytes" in outcome else {})
                marks.set_status(mark.id, "done", by_whom, outcome, finished_at=now, outcome=outcome["outcome"],
                                 **actual)
            done.append(marks.get(mark.id))
        return done
    finally:
        marks.release_run_lock()


def _carry_out(catalogue: Catalogue, mark: Mark, data_dir: Path) -> dict:
    """执行一个标记并给出结果；先检查文件还是标记时的那个文件。"""
    if mark.file_id is None:
        raise CannotDowngrade("its place was forgotten since it was marked")
    if not mark.path.exists():
        started = sum(1 for entry in Marks(catalogue).history(mark.id) if entry.event == "started")
        if started > 1:  # 上一次执行在记下结果以前停了：文件已经由它处理掉
            return {"outcome": "it was already gone: the run before stopped before recording it"}
        raise CannotDowngrade("the file is no longer there")
    before = mark.path.stat().st_size
    if mark.sha256 is None:
        if before != 0:
            raise CannotDowngrade("the file is no longer empty")
    elif sha256_of(mark.path) != mark.sha256:
        raise CannotDowngrade("the file changed since it was marked")
    if mark.action == "delete":
        if deletes_only_copy(mark):  # N1.1, checked again: a mark from before the rule never runs
            raise CannotDowngrade(ONLY_COPY)
        if mark.keep_path is not None:
            _check_kept(mark)
        mark.path.unlink()
        _removed(catalogue, mark, "deleted in clean-up")
        stays = f"; {mark.keep_path} stays" if mark.keep_path else ""
        return {"outcome": f"deleted{stays}", "freed_bytes": before}
    if mark.level in REPLACING:
        row = next((r for r in Inventory(catalogue).files(("active",)) if r.id == mark.file_id), None)
        package = checked_package(catalogue, row.content_id if row else None, mark.sha256)
        if package is None:
            raise CannotDowngrade("its package is missing, or does not pass its check")
        placed = place_package(package[0], mark.path)
        mark.path.unlink()
        _removed(catalogue, mark, f"replaced by {placed.name} in clean-up")
        return {"outcome": f"replaced by {placed.name}", "freed_bytes": before - package[1]}
    return _smaller_in_place(mark, data_dir, before)


def _check_kept(mark: Mark) -> None:
    """删除一份副本以前，保留的那一份必须还在，而且内容仍然完全相同（N1.1）。"""
    if not mark.keep_path.exists():
        raise CannotDowngrade(f"the copy to keep is gone: {mark.keep_path}")
    if sha256_of(mark.keep_path) == mark.sha256:
        return
    kept, removed = (content_fingerprint(p, sha256_of(p)) for p in (mark.keep_path, mark.path))
    if kept.sha256 is None or (kept.method, kept.sha256) != (removed.method, removed.sha256):
        raise CannotDowngrade(f"the copy to keep no longer has the same content: {mark.keep_path}")


def _smaller_in_place(mark: Mark, data_dir: Path, before: int) -> dict:
    """在 ffdrive 的工作文件夹里做出较小的一份，检查它，再把原文件换成它；原文件的名字和格式不变。"""
    work = data_dir / "work" / "cleanup" / str(mark.id)
    smaller = work / mark.path.name
    make = {"recording": smaller_video, "image": smaller_picture, "pdf": smaller_pdf}[content_kind(mark.path)]
    try:
        make(mark.path, smaller, mark.target)
        after = smaller.stat().st_size
        if after >= before:
            raise CannotDowngrade(f"the {mark.target}p version is not smaller ({size(after)})")
        staged = mark.path.parent / f".{mark.path.name}.ffdrive-new"
        shutil.copyfile(smaller, staged)
        os.replace(staged, mark.path)  # 在同一个文件夹里换名，一步完成
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {"outcome": f"{size(before)} → {size(after)} at {mark.target}p; the next scan records its new content",
            "freed_bytes": before - after}


def _removed(catalogue: Catalogue, mark: Mark, note: str) -> None:
    """文件已经删掉：catalogue 里马上记为 removed，不用等下一次扫描。"""
    catalogue.connection.execute("UPDATE files SET state = 'removed', note = %s WHERE id = %s", (note, mark.file_id))
