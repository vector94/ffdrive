from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from psycopg.types.json import Jsonb

from ffdrive.core.catalogue import Catalogue

OPEN = ("proposed", "approved")  # marks not finished yet; at most one per file
# A downgrade's level, named as in the requirements: A and B replace a recording with its smaller version, which keeps
# the text and slides (A) and also the sound (B); C keeps the file in its own format, smaller: a video at a lower
# resolution, a picture with fewer pixels, a PDF with smaller pictures. People only ever see what it does, in plain
# words; the letters are kept in the database.
KEPT = {"A": "the text and slides", "B": "the text, the slides and the sound"}
KEEP_ONLY = {level: f"keep only {kept}" for level, kept in KEPT.items()}
REPLACING = tuple(KEPT)  # the levels that replace a recording with its smaller version

_COLUMNS = ("id, file_id, path, place_name, sha256, size_bytes, action, level, target, keep_file_id, keep_path, why, "
            "reason, effects, freed_bytes, freed_estimated, status, proposed_by, proposed_at, approved_by, "
            "approved_at, due_at, finished_at, outcome, changed_by, changed_at, keep_offset_s, keep_end_s, "
            "ask_again_at")


class CleanupRefused(Exception):
    """A mark cannot be approved, declined, cancelled or restored now, or another process is cleaning up. `reason`
    says why, for people."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Proposal:
    """One thing proposed for a file: delete it, or downgrade it to a level."""

    file_id: int
    path: Path
    place_name: str
    sha256: str | None
    size_bytes: int
    action: str  # delete or downgrade
    level: str | None  # A, B or C (see KEPT); None for a deletion
    target: int | None  # the size level C shrinks to, such as 720
    keep_file_id: int | None  # the copy kept, when a copy is deleted
    keep_path: Path | None
    why: str  # copy, subclip, empty, large, unchanged or admin
    reason: str
    effects: str
    freed_bytes: int
    freed_estimated: bool
    keep_offset_s: float | None = None
    keep_end_s: float | None = None


@dataclass(frozen=True)
class Mark:
    id: int
    file_id: int | None
    path: Path
    place_name: str
    sha256: str | None
    size_bytes: int
    action: str
    level: str | None
    target: int | None
    keep_file_id: int | None
    keep_path: Path | None
    why: str
    reason: str
    effects: str
    freed_bytes: int
    freed_estimated: bool
    status: str
    proposed_by: str
    proposed_at: datetime
    approved_by: str | None
    approved_at: datetime | None
    due_at: datetime | None
    finished_at: datetime | None
    outcome: str | None
    changed_by: str | None  # the admin who changed this proposal; ffdrive leaves it alone when proposing again
    changed_at: datetime | None
    keep_offset_s: float | None = None
    keep_end_s: float | None = None
    ask_again_at: datetime | None = None

    @property
    def what(self) -> str:
        """What it does, in plain words: delete, or which level it downgrades to."""
        return describe(self.action, self.level, self.target)


def describe(action: str, level: str | None, target: int | None) -> str:
    """A thing to do, in plain words, such as "delete", "shrink to 720p" or "keep only the text and slides"."""
    if action == "delete":
        return "delete"
    if action == "compress":
        return "keep what repeats once, and rebuild it when opened"
    if level == "C":
        return f"shrink to {target}p" if target else "shrink one size"
    return KEEP_ONLY[level]


@dataclass(frozen=True)
class HistoryEntry:
    mark_id: int
    at: datetime
    event: str
    by_whom: str
    detail: dict


class Marks:
    """Clean-up marks and their history, kept in the catalogue's database. The SQL for them is here."""

    def __init__(self, catalogue: Catalogue):
        self._conn = catalogue.connection

    def add(self, proposal: Proposal, by_whom: str) -> Mark:
        row = self._conn.execute(
            f"INSERT INTO cleanup_marks (file_id, path, place_name, sha256, size_bytes, action, level, target, "
            f"keep_file_id, keep_path, keep_offset_s, keep_end_s, why, reason, effects, freed_bytes, freed_estimated, "
            f"status, proposed_by) "
            f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'proposed', %s) "
            f"RETURNING {_COLUMNS}",
            (proposal.file_id, str(proposal.path), proposal.place_name, proposal.sha256, proposal.size_bytes,
             proposal.action, proposal.level, proposal.target, proposal.keep_file_id,
             str(proposal.keep_path) if proposal.keep_path else None, proposal.keep_offset_s, proposal.keep_end_s,
             proposal.why, proposal.reason, proposal.effects,
             proposal.freed_bytes, proposal.freed_estimated, by_whom)).fetchone()
        mark = _mark(row)
        self.note(mark.id, "proposed", by_whom, {"what": mark.what, "reason": mark.reason})
        return mark

    def refresh(self, mark_id: int, proposal: Proposal) -> None:
        """Give a mark that is still proposed the latest reason, effects and space freed."""
        self._conn.execute(
            "UPDATE cleanup_marks SET sha256 = %s, size_bytes = %s, keep_file_id = %s, keep_path = %s, "
            "keep_offset_s = %s, keep_end_s = %s, reason = %s, effects = %s, freed_bytes = %s, freed_estimated = %s "
            "WHERE id = %s AND status = 'proposed'",
            (proposal.sha256, proposal.size_bytes, proposal.keep_file_id,
             str(proposal.keep_path) if proposal.keep_path else None, proposal.keep_offset_s, proposal.keep_end_s,
             proposal.reason, proposal.effects, proposal.freed_bytes, proposal.freed_estimated, mark_id))

    def change(self, mark: Mark, proposal: Proposal, by_whom: str, now: datetime) -> Mark:
        """The admin changes a mark that is still proposed to something else: delete, or downgrade to a level and
        size. The reason stays; the effects and the space freed are replaced."""
        self._conn.execute(
            "UPDATE cleanup_marks SET action = %s, level = %s, target = %s, keep_file_id = %s, keep_path = %s, "
            "keep_offset_s = %s, keep_end_s = %s, effects = %s, freed_bytes = %s, freed_estimated = %s, "
            "changed_by = %s, changed_at = %s WHERE id = %s AND status = 'proposed'",
            (proposal.action, proposal.level, proposal.target, proposal.keep_file_id,
             str(proposal.keep_path) if proposal.keep_path else None, proposal.keep_offset_s, proposal.keep_end_s,
             proposal.effects, proposal.freed_bytes, proposal.freed_estimated, by_whom, now, mark.id))
        changed = self.get(mark.id)
        self.note(mark.id, "changed", by_whom, {"from": mark.what, "to": changed.what})
        return changed

    def get(self, mark_id: int) -> Mark:
        row = self._conn.execute(f"SELECT {_COLUMNS} FROM cleanup_marks WHERE id = %s", (mark_id,)).fetchone()
        if row is None:
            raise KeyError(mark_id)
        return _mark(row)

    def open_marks(self) -> dict[int, Mark]:
        """The unfinished mark of every file that has one, by file id."""
        rows = self._conn.execute(f"SELECT {_COLUMNS} FROM cleanup_marks WHERE status = ANY(%s) AND file_id IS NOT NULL",
                                  (list(OPEN),)).fetchall()
        return {mark.file_id: mark for mark in map(_mark, rows)}

    def orphaned_proposals(self, by_whom: str) -> list[Mark]:
        """Marks still proposed that belong to no file any more, after their place was forgotten."""
        rows = self._conn.execute(
            f"SELECT {_COLUMNS} FROM cleanup_marks WHERE status = 'proposed' AND proposed_by = %s AND file_id IS NULL "
            "ORDER BY id", (by_whom,)).fetchall()
        return [_mark(row) for row in rows]

    def all(self, statuses: tuple[str, ...] | None = None) -> list[Mark]:
        """The marks, the newest first; optionally only those in some statuses."""
        rows = self._conn.execute(
            f"SELECT {_COLUMNS} FROM cleanup_marks WHERE (%s::text[] IS NULL OR status = ANY(%s)) ORDER BY id DESC",
            (list(statuses) if statuses else None, list(statuses) if statuses else None)).fetchall()
        return [_mark(row) for row in rows]

    def kept_files(self, file_ids: set[int]) -> dict[int, tuple[str, int]]:
        """The place and size, as they are now, of the copies kept when other copies are deleted, by file id."""
        rows = self._conn.execute("SELECT f.id, p.name, f.size_bytes FROM files f JOIN places p ON p.id = f.place_id "
                                  "WHERE f.id = ANY(%s)", (list(file_ids),)).fetchall()
        return {file_id: (place, size_bytes) for file_id, place, size_bytes in rows}

    def declined(self, proposal: Proposal) -> bool:
        """Whether the admin already declined the same thing for the same content; if so, it is not proposed again."""
        return self._conn.execute(
            "SELECT 1 FROM cleanup_marks WHERE status = 'declined' AND ask_again_at IS NULL AND path = %s "
            "AND sha256 IS NOT DISTINCT FROM %s AND action = %s AND level IS NOT DISTINCT FROM %s "
            "AND target IS NOT DISTINCT FROM %s LIMIT 1",
            (str(proposal.path), proposal.sha256, proposal.action, proposal.level, proposal.target)).fetchone() is not None

    def asked_later(self, now: datetime) -> set[Path]:
        """The paths of declined marks whose ask-again day has not come yet."""
        rows = self._conn.execute(
            "SELECT DISTINCT path FROM cleanup_marks WHERE status = 'declined' AND ask_again_at > %s",
            (now,),
        ).fetchall()
        return {Path(row[0]) for row in rows}

    def due(self, now: datetime) -> list[Mark]:
        """Approved marks whose day has come, the earliest first."""
        rows = self._conn.execute(f"SELECT {_COLUMNS} FROM cleanup_marks WHERE status = 'approved' AND due_at <= %s "
                                  "ORDER BY due_at, id", (now,)).fetchall()
        return [_mark(row) for row in rows]

    def set_status(self, mark_id: int, status: str, by_whom: str, detail: dict | None = None, **fields) -> None:
        """Change a mark's status, noted in its history. `fields` are columns to change with it, such as due_at."""
        names = ["status", *fields]
        self._conn.execute(f"UPDATE cleanup_marks SET {', '.join(f'{n} = %s' for n in names)} WHERE id = %s",
                           (status, *fields.values(), mark_id))
        self.note(mark_id, status, by_whom, detail or {})

    def note(self, mark_id: int, event: str, by_whom: str, detail: dict) -> None:
        self._conn.execute("INSERT INTO cleanup_history (mark_id, event, by_whom, detail) VALUES (%s, %s, %s, %s)",
                           (mark_id, event, by_whom, Jsonb(detail)))

    def history(self, mark_id: int) -> list[HistoryEntry]:
        rows = self._conn.execute("SELECT mark_id, at, event, by_whom, detail FROM cleanup_history WHERE mark_id = %s "
                                  "ORDER BY id", (mark_id,)).fetchall()
        return [HistoryEntry(*row) for row in rows]

    def take_run_lock(self) -> bool:
        """Take the lock for carrying out clean-up, on this connection. Gives False at once, without waiting, when
        another process is carrying it out."""
        return self._conn.execute("SELECT pg_try_advisory_lock(hashtext('ffdrive-cleanup'))").fetchone()[0]

    def release_run_lock(self) -> None:
        self._conn.execute("SELECT pg_advisory_unlock(hashtext('ffdrive-cleanup'))")


def _mark(row: tuple) -> Mark:
    values = list(row)
    values[2] = Path(values[2])
    values[10] = Path(values[10]) if values[10] else None
    return Mark(*values)
