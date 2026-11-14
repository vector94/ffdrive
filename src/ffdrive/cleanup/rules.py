"""General clean-up and importance rules (UC6: 6.1, 6.2, 6.3).

The storage admin can set general rules for what clean-up leaves alone and what counts as old or large, and can preview
what a rule change would catch before saving it (6.1). Content owners and admins can also lock individual files as
important (6.2), which shields them from automatic deletions and downgrades across rescans.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from psycopg.types.json import Jsonb

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.models import PRESENT_STATES, FileRow
from ffdrive.storage.inventory import Inventory
from ffdrive.storage.large import LARGE_BYTES

DEFAULT_UNCHANGED_DAYS = 365
DEFAULT_LEAVE_ALONE_FROM = 0.5
DEFAULT_PRECISE_AFTER_DAYS = 365
DEFAULT_PRECISE_MIN_SHARE = 0.25
DEFAULT_REBUILT_MAX_BYTES = 2_000_000_000


@dataclass(frozen=True)
class CleanupRules:
    unchanged_days: int = DEFAULT_UNCHANGED_DAYS
    leave_alone_from: float = DEFAULT_LEAVE_ALONE_FROM
    large_bytes: dict[str, int] = field(default_factory=lambda: dict(LARGE_BYTES))
    protected_places: tuple[str, ...] = ()
    important_globs: tuple[str, ...] = ()
    auto_approve_subclips: bool = True
    changed_by: str | None = None
    changed_at: datetime | None = None
    precise_after_days: int = DEFAULT_PRECISE_AFTER_DAYS  # precise compression: only files not saved for this long
    precise_min_share: float = DEFAULT_PRECISE_MIN_SHARE  # and only when at least this share repeats in other files
    rebuilt_max_bytes: int = DEFAULT_REBUILT_MAX_BYTES  # what the copies rebuilt for opening compressed files may take


@dataclass(frozen=True)
class RulesPreview:
    would_propose_files: int
    would_propose_bytes: int
    protected_files: int
    protected_bytes: int


def cleanup_rules(catalogue: Catalogue) -> CleanupRules:
    """The active clean-up governance rules, falling back to ffdrive's defaults when none were saved yet."""
    row = catalogue.connection.execute("SELECT value FROM settings WHERE name = 'cleanup_rules'").fetchone()
    raw = row[0] if row else {}
    large = dict(LARGE_BYTES) | {k: int(v) for k, v in (raw.get("large_bytes") or {}).items()}
    raw_by = raw.get("changed_by")
    raw_at = raw.get("changed_at")
    return CleanupRules(
        unchanged_days=int(raw.get("unchanged_days", DEFAULT_UNCHANGED_DAYS)),
        leave_alone_from=float(raw.get("leave_alone_from", DEFAULT_LEAVE_ALONE_FROM)),
        large_bytes=large,
        protected_places=tuple(raw.get("protected_places") or ()),
        important_globs=tuple(raw.get("important_globs") or ()),
        auto_approve_subclips=bool(raw.get("auto_approve_subclips", True)),
        changed_by=str(raw_by) if raw_by is not None else None,
        changed_at=datetime.fromisoformat(raw_at) if raw_at is not None else None,
        precise_after_days=int(raw.get("precise_after_days", DEFAULT_PRECISE_AFTER_DAYS)),
        precise_min_share=float(raw.get("precise_min_share", DEFAULT_PRECISE_MIN_SHARE)),
        rebuilt_max_bytes=int(raw.get("rebuilt_max_bytes", DEFAULT_REBUILT_MAX_BYTES)),
    )


def validate_rules(*, unchanged_days: int, leave_alone_from: float, large_bytes: dict[str, int],
                   protected_places: list[str] | tuple[str, ...],
                   important_globs: list[str] | tuple[str, ...],
                   auto_approve_subclips: bool = True, precise_after_days: int = DEFAULT_PRECISE_AFTER_DAYS,
                   precise_min_share: float = DEFAULT_PRECISE_MIN_SHARE,
                   rebuilt_max_bytes: int = DEFAULT_REBUILT_MAX_BYTES) -> CleanupRules:
    if not (1 <= unchanged_days <= 36500):
        raise ValueError("unchanged_days must be between 1 and 36500 days")
    if not (0.0 <= leave_alone_from <= 1.0):
        raise ValueError("leave_alone_from must be between 0 and 1")
    if not (1 <= precise_after_days <= 36500):
        raise ValueError("precise_after_days must be between 1 and 36500 days")
    if not (0.0 < precise_min_share <= 1.0):
        raise ValueError("precise_min_share must be more than 0 and at most 1")
    if rebuilt_max_bytes < 1:
        raise ValueError("rebuilt_max_bytes must be at least 1 byte")
    merged_large = dict(LARGE_BYTES)
    for kind, value in large_bytes.items():
        if kind not in LARGE_BYTES:
            raise ValueError(f"unknown file kind for large_bytes: {kind}")
        if int(value) < 1:
            raise ValueError(f"large_bytes for {kind} must be at least 1 byte")
        merged_large[kind] = int(value)
    places = tuple(sorted({p.strip() for p in protected_places if p and p.strip()}))
    globs = tuple(dict.fromkeys(g.strip() for g in important_globs if g and g.strip()))
    return CleanupRules(
        unchanged_days=int(unchanged_days),
        leave_alone_from=float(leave_alone_from),
        large_bytes=merged_large,
        protected_places=places,
        important_globs=globs,
        auto_approve_subclips=bool(auto_approve_subclips),
        precise_after_days=int(precise_after_days),
        precise_min_share=float(precise_min_share),
        rebuilt_max_bytes=int(rebuilt_max_bytes),
    )


def set_cleanup_rules(catalogue: Catalogue, *, unchanged_days: int | None = None,
                      leave_alone_from: float | None = None, large_bytes: dict[str, int] | None = None,
                      protected_places: list[str] | None = None,
                      important_globs: list[str] | None = None,
                      auto_approve_subclips: bool | None = None,
                      precise_after_days: int | None = None,
                      precise_min_share: float | None = None,
                      rebuilt_max_bytes: int | None = None,
                      changed_by: str | None = None,
                      changed_at: datetime | None = None) -> CleanupRules:
    current = cleanup_rules(catalogue)
    updated = replace(
        validate_rules(
            unchanged_days=current.unchanged_days if unchanged_days is None else unchanged_days,
            leave_alone_from=current.leave_alone_from if leave_alone_from is None else leave_alone_from,
            large_bytes=current.large_bytes if large_bytes is None else (dict(current.large_bytes) | large_bytes),
            protected_places=current.protected_places if protected_places is None else protected_places,
            important_globs=current.important_globs if important_globs is None else important_globs,
            auto_approve_subclips=(
                current.auto_approve_subclips if auto_approve_subclips is None else auto_approve_subclips
            ),
            precise_after_days=current.precise_after_days if precise_after_days is None else precise_after_days,
            precise_min_share=current.precise_min_share if precise_min_share is None else precise_min_share,
            rebuilt_max_bytes=current.rebuilt_max_bytes if rebuilt_max_bytes is None else rebuilt_max_bytes,
        ),
        changed_by=changed_by,
        changed_at=changed_at,
    )
    payload = {
        "unchanged_days": updated.unchanged_days,
        "leave_alone_from": updated.leave_alone_from,
        "large_bytes": updated.large_bytes,
        "protected_places": list(updated.protected_places),
        "important_globs": list(updated.important_globs),
        "auto_approve_subclips": updated.auto_approve_subclips,
        "precise_after_days": updated.precise_after_days,
        "precise_min_share": updated.precise_min_share,
        "rebuilt_max_bytes": updated.rebuilt_max_bytes,
        "changed_by": updated.changed_by,
        "changed_at": updated.changed_at.isoformat() if updated.changed_at is not None else None,
    }
    catalogue.connection.execute(
        "INSERT INTO settings (name, value) VALUES ('cleanup_rules', %s) "
        "ON CONFLICT (name) DO UPDATE SET value = EXCLUDED.value",
        (Jsonb(payload),),
    )
    return updated


def is_protected_important(row: FileRow, rules: CleanupRules) -> bool:
    """Whether a file is shielded from automatic clean-up because an owner marked it important (6.2) or it matches a
    protected place or path pattern (6.1)."""
    if row.important:
        return True
    if row.place_name in rules.protected_places:
        return True
    if rules.important_globs:
        full = str(row.path).replace("\\", "/").lower()
        name = row.path.name.lower()
        for pattern in rules.important_globs:
            pat = pattern.replace("\\", "/").lower()
            if fnmatch.fnmatch(full, pat) or fnmatch.fnmatch(name, pat):
                return True
    return False


def preview_rules(catalogue: Catalogue, rules: CleanupRules, now: datetime) -> RulesPreview:
    """See what `rules` would propose and how many active files they protect, without changing anything (6.1)."""
    from ffdrive.cleanup.propose import find_proposals

    active = Inventory(catalogue).files(("active",))
    protected = [row for row in active if is_protected_important(row, rules)]
    proposals = find_proposals(catalogue, now, rules=rules)
    return RulesPreview(
        would_propose_files=len(proposals),
        would_propose_bytes=sum(p.freed_bytes for p in proposals),
        protected_files=len(protected),
        protected_bytes=sum(row.size_bytes for row in protected),
    )


def important_files(catalogue: Catalogue) -> list[FileRow]:
    """Every present file in the scanned places that an owner or admin locked as important (6.2)."""
    return [row for row in Inventory(catalogue).files(PRESENT_STATES) if row.important]


def mark_file_important(catalogue: Catalogue, path: Path, *, important: bool = True, note: str | None = None,
                        by_whom: str, now: datetime) -> FileRow:
    """Lock or unlock `path` as important (6.2). Locking withdraws any open proposed mark and cancels any approved mark
    on the file, then refreshes clean-up proposals."""
    from ffdrive.cleanup.marks import Marks
    from ffdrive.cleanup.propose import file_at, refresh_proposals

    row = file_at(catalogue, path)
    marks = Marks(catalogue)
    with catalogue.transaction():
        Inventory(catalogue).set_important(row.id, important, note)
        if important:
            existing = marks.open_marks().get(row.id)
            if existing is not None:
                if existing.status == "proposed":
                    marks.set_status(existing.id, "withdrawn", by_whom, {"reason": "marked important"})
                elif existing.status == "approved":
                    marks.set_status(
                        existing.id,
                        "cancelled",
                        by_whom,
                        {"reason": "marked important"},
                        finished_at=now,
                        outcome="cancelled because the file was marked important",
                    )
    refresh_proposals(catalogue, now)
    updated = Inventory(catalogue).file_by_id(row.id)
    assert updated is not None
    return updated
