from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ffdrive.core.catalogue import Catalogue
from ffdrive.cleanup.marks import REPLACING, Mark, Marks
from ffdrive.storage.inventory import Inventory
from ffdrive.core.models import PRESENT_STATES


@dataclass(frozen=True)
class StageStats:
    """How many files a stage of clean-up holds, and the space they free."""

    files: int
    freed_bytes: int
    freed_estimated: bool


@dataclass(frozen=True)
class CleanupStats:
    """The storage clean-up is expected to free, across how many files, what is left after it, and what was carried
    out."""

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
    """What the scanned storage takes now; the space the marks still to come (proposed, or approved and waiting for
    their day) are expected to free, across how many files; and what was carried out."""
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
            if row.sha256 == mark.sha256:  # shrunk, not scanned since: counted at its new size
                before_bytes -= min(row.size_bytes, max(0, mark.freed_bytes))
                adjusted_b.add(mark.file_id)
        elif (placed := placed_package(mark)) is not None:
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


def placed_package(mark: Mark) -> Path | None:
    """Where clean-up put a recording's smaller version when it carried out this mark, next to where the recording
    was; None for a mark that replaced no recording."""
    if mark.status == "done" and mark.level in REPLACING and mark.outcome and mark.outcome.startswith("replaced by "):
        return mark.path.parent / mark.outcome.removeprefix("replaced by ")
    return None


def placed_bytes(catalogue: Catalogue) -> int:
    """The space the smaller versions clean-up put in storage take, in the places of the recordings it replaced:
    ffdrive's own data, which the scanner leaves out of the places' files."""
    placed = {package for mark in Marks(catalogue).all(("done",)) if (package := placed_package(mark)) is not None}
    return sum(file.stat().st_size for package in placed for file in package.rglob("*") if file.is_file())


def _stage(marks: list[Mark]) -> StageStats:
    return StageStats(files=len(marks), freed_bytes=sum(m.freed_bytes for m in marks),
                      freed_estimated=any(m.freed_estimated for m in marks))
