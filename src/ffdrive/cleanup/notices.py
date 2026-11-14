"""Owner notices before clean-up replaces or removes files (8.10).

Before replacing a file with a smaller version (or moving a duplicate copy to the bin), ffdrive groups open marks by
the file's owner, writes a plain-English notice saying what will happen, what is kept, and how long the bin holds the
original, and gives a one-step way to keep the original untouched.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ffdrive.cleanup.bin import bin_days
from ffdrive.cleanup.marks import Mark, Marks
from ffdrive.core.catalogue import Catalogue
from ffdrive.core.readable import size

UNASSIGNED = "unassigned"


@dataclass(frozen=True)
class NoticeItem:
    mark_id: int
    path: Path
    place_name: str
    action: str
    what: str
    effects: str
    keep_path: Path | None
    freed_bytes: int
    freed_estimated: bool
    status: str
    due_at: datetime | None


@dataclass(frozen=True)
class OwnerNotice:
    owner: str
    files: int
    downgrades: int
    deletions: int
    freed_bytes: int
    freed_estimated: bool
    earliest_due_at: datetime | None
    items: list[NoticeItem]
    message: str


def owner_notices(catalogue: Catalogue, *, owner: str | None = None) -> list[OwnerNotice]:
    """Notices for every owner who has proposed or approved clean-up marks (8.10), named owners first."""
    open_marks = Marks(catalogue).all(("proposed", "approved"))
    if not open_marks:
        return []
    file_ids = [m.file_id for m in open_marks if m.file_id is not None]
    owners_by_file: dict[int, str] = {}
    if file_ids:
        rows = catalogue.connection.execute(
            "SELECT id, owner FROM files WHERE id = ANY(%s)", (file_ids,)
        ).fetchall()
        owners_by_file = {fid: (raw or "").strip() or UNASSIGNED for fid, raw in rows}

    wanted = owner.strip().lower() if owner and owner.strip() else None
    grouped: dict[str, list[Mark]] = {}
    for mark in open_marks:
        who = owners_by_file.get(mark.file_id, UNASSIGNED) if mark.file_id is not None else UNASSIGNED
        if wanted is not None and who.lower() != wanted:
            continue
        grouped.setdefault(who, []).append(mark)

    days = bin_days(catalogue)
    ordered_owners = sorted(grouped, key=lambda name: (name == UNASSIGNED, name.lower()))
    return [_build_notice(who, grouped[who], days) for who in ordered_owners]


def keep_original(catalogue: Catalogue, mark_id: int, by_whom: str, now: datetime) -> Mark:
    """Keep a file as it is in answer to an owner notice (8.10): declines a proposed mark or cancels an approved one."""
    from ffdrive.cleanup.carry import cancel, decline

    mark = Marks(catalogue).get(mark_id)
    if mark.status == "proposed":
        return decline(catalogue, [mark_id], by_whom)[0]
    if mark.status == "approved":
        return cancel(catalogue, [mark_id], by_whom, now)[0]
    from ffdrive.cleanup.marks import CleanupRefused

    raise CleanupRefused(f"mark {mark_id} is {mark.status}; only a proposed or approved mark can be kept as it is")


def _build_notice(owner: str, marks: list[Mark], days: dict[str, int]) -> OwnerNotice:
    ordered = sorted(marks, key=lambda m: (m.action != "downgrade", -m.freed_bytes, str(m.path)))
    items = [
        NoticeItem(
            mark_id=m.id,
            path=m.path,
            place_name=m.place_name,
            action=m.action,
            what=m.what,
            effects=m.effects,
            keep_path=m.keep_path,
            freed_bytes=m.freed_bytes,
            freed_estimated=m.freed_estimated,
            status=m.status,
            due_at=m.due_at,
        )
        for m in ordered
    ]
    downgrades = sum(1 for m in ordered if m.action == "downgrade")
    deletions = sum(1 for m in ordered if m.action == "delete")
    freed_bytes = sum(m.freed_bytes for m in ordered)
    freed_estimated = any(m.freed_estimated for m in ordered) and freed_bytes > 0
    dues = [m.due_at for m in ordered if m.due_at is not None]
    earliest = min(dues) if dues else None
    return OwnerNotice(
        owner=owner,
        files=len(ordered),
        downgrades=downgrades,
        deletions=deletions,
        freed_bytes=freed_bytes,
        freed_estimated=freed_estimated,
        earliest_due_at=earliest,
        items=items,
        message=_compose_message(owner, items, freed_bytes, freed_estimated, days),
    )


def _compose_message(owner: str, items: list[NoticeItem], freed_bytes: int, freed_estimated: bool,
                     days: dict[str, int]) -> str:
    greeting = f"Hello {owner}," if owner != UNASSIGNED else "Storage owner notice (files with no recorded owner),"
    freed = f"{'about ' if freed_estimated else ''}{size(freed_bytes)}"
    count_words = "1 file" if len(items) == 1 else f"{len(items)} files"
    lines = [
        greeting,
        "",
        f"ffdrive plans storage clean-up on {count_words} (freeing {freed}):",
    ]
    for item in items:
        when = f"scheduled for {item.due_at:%d %b %Y}" if item.due_at else "proposed, awaiting approval"
        saved = f"{'about ' if item.freed_estimated and item.freed_bytes else ''}{size(item.freed_bytes)}"
        lines.append(f"- {item.path.name} ({item.place_name}): {item.what} — frees {saved} ({when}). {item.effects}")
    lines += [
        "",
        f"Safety net: nothing is deleted outright. Replaced originals stay restorable in the bin for "
        f"{days['replaced']} days, and duplicate copies for {days['copies']} days. The only copy of any content is "
        f"never deleted.",
        "To keep an original untouched, click 'Keep original' on the Clean-up page before its scheduled day.",
    ]
    return "\n".join(lines)
