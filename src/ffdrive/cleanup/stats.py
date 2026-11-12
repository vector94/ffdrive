from __future__ import annotations

from dataclasses import dataclass

from ffdrive.catalogue import Catalogue
from ffdrive.cleanup.marks import REPLACING, Mark, Marks
from ffdrive.inventory import Inventory
from ffdrive.models import PRESENT_STATES


@dataclass(frozen=True)
class StageStats:
    """清理某一步的文件数和省下的空间。"""

    files: int
    freed_bytes: int
    freed_estimated: bool


@dataclass(frozen=True)
class CleanupStats:
    """清理处理多少个文件后预计释放的存储空间、清理后的剩余空间，以及已经执行完的结果。"""

    scanned_files: int
    before_bytes: int
    after_bytes: int
    files: int
    freed_bytes: int
    freed_estimated: bool
    saved_share: float
    proposed: StageStats
    approved: StageStats
    done: StageStats


def cleanup_stats(catalogue: Catalogue) -> CleanupStats:
    """扫描过的存储现在占多少、待清理的标记（提议中和已批准等待执行的）处理多少个文件后预计释放多少空间，以及已执行完的统计。"""
    present = Inventory(catalogue).files(PRESENT_STATES)
    present_by_id = {row.id: row for row in present}
    all_marks = Marks(catalogue).all()

    scanned_files = len(present)
    before_bytes = sum(row.size_bytes for row in present)
    adjusted_b: set[int] = set()
    for mark in all_marks:
        if mark.status != "done" or mark.file_id is None:
            continue
        if mark.level == "C" and mark.file_id in present_by_id and mark.file_id not in adjusted_b:
            row = present_by_id[mark.file_id]
            if row.sha256 == mark.sha256:  # 缩小以后还没有重新扫描：按缩小后的大小算
                before_bytes -= min(row.size_bytes, max(0, mark.freed_bytes))
                adjusted_b.add(mark.file_id)
        elif mark.level in REPLACING and mark.outcome and mark.outcome.startswith("replaced by "):
            placed = mark.path.parent / mark.outcome.removeprefix("replaced by ")
            prefix = f"{placed}/"
            if not any(str(row.path).startswith(prefix) for row in present) and placed.is_dir():
                before_bytes += max(0, mark.size_bytes - mark.freed_bytes)
                scanned_files += 1

    proposed = _stage([m for m in all_marks if m.status == "proposed" and m.file_id in present_by_id])
    approved = _stage([m for m in all_marks if m.status == "approved" and m.file_id in present_by_id])
    done = _stage([m for m in all_marks if m.status == "done"])

    files = proposed.files + approved.files
    freed_bytes = proposed.freed_bytes + approved.freed_bytes
    freed_estimated = proposed.freed_estimated or approved.freed_estimated
    after_bytes = max(0, before_bytes - freed_bytes)
    saved_share = min(1.0, freed_bytes / before_bytes) if before_bytes else 0.0
    return CleanupStats(scanned_files=scanned_files, before_bytes=before_bytes, after_bytes=after_bytes,
                        files=files, freed_bytes=freed_bytes, freed_estimated=freed_estimated,
                        saved_share=saved_share, proposed=proposed, approved=approved, done=done)


def _stage(marks: list[Mark]) -> StageStats:
    return StageStats(files=len(marks), freed_bytes=sum(m.freed_bytes for m in marks),
                      freed_estimated=any(m.freed_estimated for m in marks))
