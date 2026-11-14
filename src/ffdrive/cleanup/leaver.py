"""Clean-up for a departing person's files (8.4 — Stated in challenge brief).

For an employee who is leaving (identified by file `owner` and/or a `personal_drive` / home place):
  1. Proposes deleting ONLY files that have a verified copy elsewhere (or extra copies inside the drive while keeping
     one), leaving a `.ffdrive.html` redirect pointer to the kept copy.
  2. Explicitly lists every file with NO copy outside the leaver's scope (`only_copies`), never proposing to delete it
     (N1.1) so its owner can be reassigned or the file moved to a shared site.
  3. Lists unreadable / password-protected files separately (8.8).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from ffdrive.cleanup.marks import Mark, Marks, Proposal
from ffdrive.cleanup.rules import cleanup_rules, is_protected_important
from ffdrive.core.catalogue import Catalogue
from ffdrive.core.models import PRESENT_STATES, FileRow
from ffdrive.storage.content import METHODS
from ffdrive.storage.duplicates import _keep_rank
from ffdrive.storage.inventory import Inventory


@dataclass(frozen=True)
class LeaverSafeCopy:
    file_id: int
    path: Path
    place_name: str
    size_bytes: int
    sha256: str | None
    keep_file_id: int | None
    keep_path: Path | None
    keep_place: str | None
    reason: str
    already_marked: bool


@dataclass(frozen=True)
class LeaverOnlyCopy:
    file_id: int
    path: Path
    place_name: str
    size_bytes: int
    content_id: int | None
    in_library: bool
    important: bool


@dataclass(frozen=True)
class LeaverUnreadable:
    file_id: int
    path: Path
    place_name: str
    size_bytes: int
    note: str | None


@dataclass(frozen=True)
class LeaverReport:
    owner: str | None
    place: str | None
    total_files: int
    total_bytes: int
    safe_to_remove: list[LeaverSafeCopy]
    safe_freed_bytes: int
    only_copies: list[LeaverOnlyCopy]
    only_copies_bytes: int
    unreadable: list[LeaverUnreadable]


@dataclass(frozen=True)
class OwnerTarget:
    owner: str
    files: int
    bytes: int


@dataclass(frozen=True)
class PlaceTarget:
    name: str
    kind: str
    files: int
    bytes: int


@dataclass(frozen=True)
class LeaverTargets:
    owners: list[OwnerTarget]
    places: list[PlaceTarget]


def leaver_targets(catalogue: Catalogue) -> LeaverTargets:
    """Distinct owners and scanned places (personal drives first) for choosing whose files to check."""
    rows = Inventory(catalogue).files(PRESENT_STATES)
    by_owner: dict[str, list[int]] = {}
    by_place: dict[tuple[str, str], list[int]] = {}
    for row in rows:
        who = (row.owner or "").strip()
        if who:
            by_owner.setdefault(who, []).append(row.size_bytes)
        by_place.setdefault((row.place_name, row.place_kind), []).append(row.size_bytes)
    owners = sorted(
        (OwnerTarget(who, len(sizes), sum(sizes)) for who, sizes in by_owner.items()),
        key=lambda t: (-t.bytes, t.owner.lower()),
    )
    places = sorted(
        (PlaceTarget(name, kind, len(sizes), sum(sizes)) for (name, kind), sizes in by_place.items()),
        key=lambda p: (p.kind != "personal_drive", -p.bytes, p.name.lower()),
    )
    return LeaverTargets(owners=owners, places=places)


def leaver_report(catalogue: Catalogue, *, owner: str | None = None, place: str | None = None) -> LeaverReport:
    """Inspect a departing person's files without changing anything (8.4, N1.5)."""
    clean_owner = (owner or "").strip() or None
    clean_place = (place or "").strip() or None
    if clean_owner is None and clean_place is None:
        raise ValueError("give an owner or a place to check a leaver's files")

    all_present = Inventory(catalogue).files(PRESENT_STATES)
    rules = cleanup_rules(catalogue)
    open_marks = Marks(catalogue).open_marks()

    def in_scope(row: FileRow) -> bool:
        if clean_owner is not None and (row.owner or "").strip().lower() != clean_owner.lower():
            return False
        if clean_place is not None and row.place_name != clean_place:
            return False
        return True

    by_content: dict[tuple[str, str], list[FileRow]] = defaultdict(list)
    for row in all_present:
        if row.state in PRESENT_STATES and row.content_id is not None:
            key = (row.content_method, row.content_sha256) if row.content_sha256 is not None else (METHODS["bytes"], row.sha256)
            by_content[key].append(row)

    leaver_rows = [row for row in all_present if in_scope(row)]
    content_ids = [row.content_id for row in leaver_rows if row.content_id is not None]
    in_lib = catalogue.in_library(content_ids) if content_ids else set()

    safe: list[LeaverSafeCopy] = []
    only_copies: list[LeaverOnlyCopy] = []
    unreadable: list[LeaverUnreadable] = []
    kept_inside_ids: set[int] = set()

    # Pre-select the one copy inside the leaver's scope that must stay when no copy exists outside (N1.1).
    for key, copies in by_content.items():
        outside = [c for c in copies if not in_scope(c) and not _marked_for_delete(c.id, open_marks)]
        if not outside:
            inside = [c for c in copies if in_scope(c)]
            if inside:
                kept_inside_ids.add(min(inside, key=_keep_rank).id)

    for row in leaver_rows:
        if row.state == "unreadable":
            unreadable.append(LeaverUnreadable(row.id, row.path, row.place_name, row.size_bytes, row.note))
        elif row.state == "empty":
            if is_protected_important(row, rules):
                only_copies.append(LeaverOnlyCopy(row.id, row.path, row.place_name, 0, None, False, True))
            else:
                safe.append(LeaverSafeCopy(
                    file_id=row.id, path=row.path, place_name=row.place_name, size_bytes=0, sha256=None,
                    keep_file_id=None, keep_path=None, keep_place=None,
                    reason="an empty file in the departing user's files",
                    already_marked=row.id in open_marks,
                ))
        elif row.state in PRESENT_STATES:
            if is_protected_important(row, rules) or row.id in kept_inside_ids or row.content_id is None:
                only_copies.append(LeaverOnlyCopy(
                    file_id=row.id, path=row.path, place_name=row.place_name, size_bytes=row.size_bytes,
                    content_id=row.content_id, in_library=bool(row.content_id in in_lib),
                    important=is_protected_important(row, rules),
                ))
                continue
            key = (row.content_method, row.content_sha256) if row.content_sha256 is not None else (METHODS["bytes"], row.sha256)
            copies = by_content[key]
            outside = [c for c in copies if not in_scope(c) and not _marked_for_delete(c.id, open_marks)]
            if outside:
                keep = min(outside, key=_keep_rank)
                reason = f"a copy exists in {keep.place_name} ({keep.path.name})"
            else:
                inside_keepers = [c for c in copies if c.id in kept_inside_ids]
                keep = inside_keepers[0]
                reason = f"extra copy inside the leaver's files; {keep.path.name} is kept for handover"
            safe.append(LeaverSafeCopy(
                file_id=row.id, path=row.path, place_name=row.place_name, size_bytes=row.size_bytes,
                sha256=row.sha256, keep_file_id=keep.id, keep_path=keep.path, keep_place=keep.place_name,
                reason=reason, already_marked=row.id in open_marks,
            ))

    safe.sort(key=lambda s: (-s.size_bytes, str(s.path)))
    only_copies.sort(key=lambda o: (not o.important, -o.size_bytes, str(o.path)))
    unreadable.sort(key=lambda u: str(u.path))
    return LeaverReport(
        owner=clean_owner,
        place=clean_place,
        total_files=len(leaver_rows),
        total_bytes=sum(r.size_bytes for r in leaver_rows),
        safe_to_remove=safe,
        safe_freed_bytes=sum(s.size_bytes for s in safe),
        only_copies=only_copies,
        only_copies_bytes=sum(o.size_bytes for o in only_copies),
        unreadable=unreadable,
    )


def propose_leaver_cleanup(catalogue: Catalogue, *, owner: str | None = None, place: str | None = None,
                           by_whom: str = "ffdrive") -> tuple[LeaverReport, list[Mark]]:
    """Create deletion proposals for a leaver's safe copies only; never touches only_copies or unreadable files."""
    report = leaver_report(catalogue, owner=owner, place=place)
    marks = Marks(catalogue)
    added: list[Mark] = []
    with catalogue.transaction():
        open_marks = marks.open_marks()
        for item in report.safe_to_remove:
            if item.file_id in open_marks:
                continue
            effects = (
                f"Nothing is lost: {item.keep_path} stays."
                if item.keep_path is not None
                else "Nothing is lost: the file is empty."
            )
            proposal = Proposal(
                file_id=item.file_id,
                path=item.path,
                place_name=item.place_name,
                sha256=item.sha256,
                size_bytes=item.size_bytes,
                action="delete",
                level=None,
                target=None,
                keep_file_id=item.keep_file_id,
                keep_path=item.keep_path,
                why="leaver",
                reason=item.reason,
                effects=effects,
                freed_bytes=item.size_bytes,
                freed_estimated=False,
            )
            if not marks.declined(proposal):
                added.append(marks.add(proposal, by_whom))
    refreshed = leaver_report(catalogue, owner=owner, place=place)
    return refreshed, added


def _marked_for_delete(file_id: int, open_marks: dict[int, Mark]) -> bool:
    mark = open_marks.get(file_id)
    return mark is not None and mark.action == "delete"
