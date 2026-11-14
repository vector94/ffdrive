from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ffdrive.core.catalogue import Catalogue
from ffdrive.cleanup.marks import Mark, Marks


@dataclass(frozen=True)
class DuplicateProposals:
    """A group of exact copies: the one kept, and the others, proposed for deletion."""

    keep_path: Path
    keep_file_id: int | None  # the copy kept, shown with the copies so the administrator may keep another
    keep_bytes: int
    keep_place: str | None  # the place the copy kept is in; None: it is no longer in a scanned place
    size_bytes: int  # the size of one copy, the largest of them
    files: int  # the copy kept plus the copies proposed for deletion
    copies: list[Mark]  # the copies proposed for deletion (or changed to a downgrade by the admin), by place and path
    freed_bytes: int


@dataclass(frozen=True)
class ProposalGroups:
    """The marks still proposed on the clean-up page, grouped by kind, all read straight from the marks in the
    database."""

    duplicates: list[DuplicateProposals]  # the largest first, and of the same size, the one with most copies first
    downgrades: list[Mark]  # the largest file first
    empty: list[Mark]  # by path
    subclips: list[Mark] = field(default_factory=list)  # verified sub-clips when auto-approval is turned off
    repeated: list[Mark] = field(default_factory=list)  # files precise compression keeps the repeats of once


def proposal_groups(catalogue: Catalogue) -> ProposalGroups:
    """Group the marks still proposed: marks on exact copies into duplicate groups by the copy kept, verified sub-clips
    in their own group, downgrades in one group, and deletions of empty files in another."""
    marks = Marks(catalogue)
    proposed = marks.all(("proposed",))
    kept = marks.kept_files({mark.keep_file_id for mark in proposed if mark.keep_file_id is not None})
    by_keep: dict[Path, list[Mark]] = {}
    subclips: list[Mark] = []
    downgrades: list[Mark] = []
    empty: list[Mark] = []
    repeated: list[Mark] = []
    for mark in proposed:
        if mark.action == "compress":
            repeated.append(mark)
        elif mark.why == "empty" or (mark.action == "delete" and mark.sha256 is None):
            empty.append(mark)
        elif mark.why == "subclip":
            subclips.append(mark)
        elif mark.keep_path is not None:  # a copy to delete, or one the admin changed to downgrade: still in its group
            by_keep.setdefault(mark.keep_path, []).append(mark)
        else:  # a downgrade, or one the admin changed to deleting the only copy before that was refused
            downgrades.append(mark)

    duplicates = []
    for keep_path, copies in by_keep.items():
        keep_id = next((mark.keep_file_id for mark in copies if mark.keep_file_id is not None), None)
        keep_place, keep_bytes = kept.get(keep_id, (None, 0))
        duplicates.append(DuplicateProposals(
            keep_path=keep_path, keep_file_id=keep_id, keep_bytes=keep_bytes, keep_place=keep_place,
            size_bytes=max(keep_bytes, *(m.size_bytes for m in copies)),
            files=1 + len(copies), copies=sorted(copies, key=lambda m: (m.place_name, str(m.path))),
            freed_bytes=sum(mark.freed_bytes for mark in copies)))
    duplicates.sort(key=lambda group: (-group.size_bytes, -group.files, str(group.keep_path)))
    subclips.sort(key=lambda mark: (-mark.size_bytes, str(mark.path)))
    downgrades.sort(key=lambda mark: (-mark.size_bytes, str(mark.path)))
    empty.sort(key=lambda mark: str(mark.path))
    repeated.sort(key=lambda mark: (-mark.freed_bytes, str(mark.path)))
    return ProposalGroups(duplicates=duplicates, downgrades=downgrades, empty=empty, subclips=subclips,
                          repeated=repeated)
