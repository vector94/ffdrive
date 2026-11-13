"""The places the admin chose to scan, and the files found in them. All the SQL for places and files is here."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb

from ffdrive.core.models import PLACE_KINDS, ContentFingerprint, FileRow, PlaceKind
from ffdrive.db.catalogue import APP_PLACE, Catalogue
from ffdrive.db.outbox import keep_access, queue_contents

# Its columns are FileRow's fields, in order.
_FILE = ("SELECT f.id, p.name, p.kind, f.path, f.size_bytes, f.owner, f.created_at, f.modified_at, f.state, f.note, "
         "f.content_id, c.sha256, f.author, f.title, f.revision, f.doc_number, f.doc_date, f.date_source, "
         "c.content_method, c.content_sha256, c.left_out, c.media_info, f.importance, f.accessed_at, "
         "f.important, f.important_rule "
         "FROM files f JOIN places p ON p.id = f.place_id LEFT JOIN contents c ON c.id = f.content_id")


class PlaceRefused(Exception):
    """A place the catalogue will not record as asked. The message says why, in words for the admin."""


class OverlappingPlaceError(PlaceRefused):
    """A folder that is, holds or lies inside another place's folder: its files would be counted twice."""


class PlaceNameTakenError(PlaceRefused):
    """A place of that name already scans another folder."""


class ReservedPlaceNameError(PlaceRefused):
    """The name of the app's own place, which holds the files added in the app; a scanned place cannot take it."""


class ScanRunningError(PlaceRefused):
    """A scan, or the forgetting of a place, is already changing the places, in this process or another.

    The new one is refused at once rather than made to wait.
    """


class UnknownPlaceError(LookupError):
    """No scanned place has that name."""


class Inventory:
    """Places and their files, kept in the catalogue's database."""

    def __init__(self, catalogue: Catalogue):
        self._catalogue = catalogue
        self._conn = catalogue.connection

    def take_scan_lock(self) -> None:
        """Inside a transaction: keep every other scan, and every forgetting of a place, out until it ends, whichever
        process runs it.

        Raises ScanRunningError at once, without waiting, when one of them holds the lock.
        """
        if not self._conn.execute("SELECT pg_try_advisory_xact_lock(hashtext('ffdrive-scan'))").fetchone()[0]:
            raise ScanRunningError("a scan is already running")

    def ensure_place(self, name: str, kind: PlaceKind | None, root: Path) -> int:
        """The id of the place called `name` that scans the folder `root`, made if new.

        A new place takes the kind given, or "folder" when none is. A known place keeps its kind unless one is given.
        Refuses the app's own place (ReservedPlaceNameError), a name that already scans another folder
        (PlaceNameTakenError), and a new folder that is, holds or lies inside another place's folder
        (OverlappingPlaceError). All three are a PlaceRefused. Folders are compared as they are on disk, so the same
        folder written in other letter case or through a firmlink is the same folder; a place's folder that can no
        longer be looked at is compared by its path.
        """
        if name == APP_PLACE:
            raise ReservedPlaceNameError(f"'{APP_PLACE}' is the app's own place; choose another name")
        if kind is not None and kind not in PLACE_KINDS:
            raise ValueError(f"a place is a {', '.join(PLACE_KINDS[:-1])} or {PLACE_KINDS[-1]}, not '{kind}'")
        root = Path(root).resolve()
        # FOR UPDATE: inside a scan's transaction, a second scan of the same place waits until this one has ended.
        existing = self._conn.execute("SELECT id, root FROM places WHERE name = %s FOR UPDATE", (name,)).fetchone()
        if existing is not None:
            place_id, place_root = existing
            if not _same_folder(root, Path(place_root)):
                raise PlaceNameTakenError(f"a place called '{name}' already scans {place_root}")
            if kind is not None:
                self._conn.execute("UPDATE places SET kind = %s WHERE id = %s", (kind, place_id))
            return place_id
        for other, other_root in self._conn.execute("SELECT name, root FROM places WHERE root IS NOT NULL"):
            _refuse_overlap(root, other, Path(other_root))
        return self._conn.execute("INSERT INTO places (name, kind, root) VALUES (%s, %s, %s) RETURNING id",
                                  (name, kind or "folder", str(root))).fetchone()[0]

    def root_of(self, place_id: int) -> Path:
        """The folder a scanned place scans, written as it was when the place was made."""
        return Path(self._conn.execute("SELECT root FROM places WHERE id = %s", (place_id,)).fetchone()[0])

    def place(self, name: str) -> tuple[int, Path]:
        """The id and folder of a scanned place; raises UnknownPlaceError when no scanned place has that name."""
        row = self._conn.execute("SELECT id, root FROM places WHERE name = %s AND kind <> 'app'", (name,)).fetchone()
        if row is None:
            raise UnknownPlaceError(f"no place called '{name}'")
        return row[0], Path(row[1])

    def schedules(self) -> list[tuple[str, str, int | None, int | None, datetime | None, str | None]]:
        """Each scanned place's name, folder, timed-scan hours, drive-full limit, last scan time, and last auto-scan
        note, ordered by name."""
        return self._conn.execute(
            "SELECT name, root, scan_every_hours, scan_when_full_percent, scanned_at, last_auto_scan FROM places "
            "WHERE kind <> 'app' ORDER BY name").fetchall()

    def set_schedule(self, name: str, every_hours: int | None, full_percent: int | None) -> bool:
        """Update a scanned place's automatic scan schedule; returns False when no scanned place has that name."""
        return self._conn.execute(
            "UPDATE places SET scan_every_hours = %s, scan_when_full_percent = %s WHERE name = %s AND kind <> 'app'",
            (every_hours, full_percent, name)).rowcount == 1

    def note_auto_scan(self, name: str, note: str) -> None:
        self._conn.execute("UPDATE places SET last_auto_scan = %s WHERE name = %s", (note, name))

    def known_file(self, place_id: int, path: Path) -> FileRow | None:
        """What was last recorded at this path of the place, in any state, or None."""
        row = self._conn.execute(_FILE + " WHERE f.place_id = %s AND f.path = %s", (place_id, str(path))).fetchone()
        return _file_row(row) if row else None

    def file_by_id(self, file_id: int) -> FileRow | None:
        """The file with this id, in any state; None when there is none."""
        row = self._conn.execute(_FILE + " WHERE f.id = %s", (file_id,)).fetchone()
        return _file_row(row) if row else None

    def files_under(self, place_id: int, folder: Path, states: tuple[str, ...] = ("active",)) -> list[FileRow]:
        """What the place recorded inside this folder and its subfolders, in these states, by path."""
        rows = self._conn.execute(
            _FILE + " WHERE f.place_id = %s AND starts_with(f.path, %s) AND f.state = ANY(%s) ORDER BY f.path",
            (place_id, os.path.join(folder, ""), list(states))).fetchall()  # the folder with a "/" at the end
        return [_file_row(row) for row in rows]

    def files_in_folder(self, place_name: str, folder: Path, states: tuple[str, ...], limit: int,
                        offset: int) -> tuple[list[FileRow], int]:
        """One page of the files directly in a folder of a scanned place (not those in its subfolders), the largest
        first, and by path for the same size; and how many there are in all. Paths compare byte by byte (COLLATE "C"),
        as tree.py sorts names, so no page repeats or skips a file."""
        prefix = os.path.join(folder, "")  # the folder with a "/" at the end
        where = (" WHERE p.name = %s AND p.kind <> 'app' AND starts_with(f.path, %s) "
                 "AND strpos(substr(f.path, %s), '/') = 0 AND f.state = ANY(%s)")
        params = (place_name, prefix, len(prefix) + 1, list(states))
        total = self._conn.execute("SELECT count(*) FROM files f JOIN places p ON p.id = f.place_id" + where,
                                   params).fetchone()[0]
        rows = self._conn.execute(_FILE + where + ' ORDER BY f.size_bytes DESC, f.path COLLATE "C" LIMIT %s OFFSET %s',
                                  (*params, limit, offset)).fetchall()
        return [_file_row(row) for row in rows], total

    def upsert_content(self, sha256: str, kind: str, size_bytes: int) -> int:
        """The id of the content with this SHA-256, added if new. A content found before keeps its kind."""
        row = self._conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, %s, %s) "
                                 "ON CONFLICT (sha256) DO NOTHING RETURNING id", (sha256, kind, size_bytes)).fetchone()
        if row is None:
            row = self._conn.execute("SELECT id FROM contents WHERE sha256 = %s", (sha256,)).fetchone()
        return row[0]

    def content_method(self, content_id: int) -> str | None:
        """The method that made this content's fingerprint; None when it has not been made yet."""
        return self._conn.execute("SELECT content_method FROM contents WHERE id = %s", (content_id,)).fetchone()[0]

    def set_content_fingerprint(self, content_id: int, fingerprint: ContentFingerprint) -> None:
        """Remember a content's fingerprint, the method that made it, the values of the fields it leaves out, and
        why its content cannot be read, if so."""
        self._conn.execute(
            "UPDATE contents SET content_sha256 = %s, content_method = %s, left_out = %s, content_note = %s "
            "WHERE id = %s", (fingerprint.sha256, fingerprint.method, Jsonb(fingerprint.left_out), fingerprint.note,
                              content_id))

    def media_info(self, content_id: int) -> dict[str, Any] | None:
        """What the scan read of this content's structure; None when it has not been read yet."""
        return self._conn.execute("SELECT media_info FROM contents WHERE id = %s", (content_id,)).fetchone()[0]

    def set_media_info(self, content_id: int, info: dict[str, Any]) -> None:
        """Remember this content's structure: its sizes, its length, the sizes of what is embedded in it."""
        self._conn.execute("UPDATE contents SET media_info = %s WHERE id = %s", (Jsonb(info), content_id))

    def set_importance(self, file_id: int, importance: float | None) -> None:
        """Remember how important a file is, from 0 to 1; None when it is not known yet."""
        self._conn.execute("UPDATE files SET importance = %s WHERE id = %s", (importance, file_id))

    def set_important(self, file_id: int, important: bool) -> None:
        self._conn.execute("UPDATE files SET important = %s WHERE id = %s", (important, file_id))

    def set_important_rule(self, file_id: int, rule: str | None) -> None:
        self._conn.execute("UPDATE files SET important_rule = %s WHERE id = %s", (rule, file_id))

    def important_rule_targets(self, place_id: int | None = None) -> list[tuple[int, Path, Path, str | None]]:
        rows = self._conn.execute(
            "SELECT f.id, p.root, f.path, f.important_rule FROM files f JOIN places p ON p.id = f.place_id "
            "WHERE p.kind <> 'app' AND f.state <> 'removed' AND (%s::bigint IS NULL OR f.place_id = %s)",
            (place_id, place_id)).fetchall()
        return [(file_id, Path(root), Path(path), rule) for file_id, root, path, rule in rows]

    def drop_files(self, file_ids: list[int]) -> set[int]:
        """Remove files matched by skip rules from the catalogue without touching disk, and return the content ids
        whose copies went."""
        if not file_ids:
            return set()
        affected = {r[0] for r in self._conn.execute(
            "SELECT content_id FROM files WHERE id = ANY(%s) AND content_id IS NOT NULL", (file_ids,))}
        keep_access(self._catalogue, affected)
        self._conn.execute("DELETE FROM files WHERE id = ANY(%s)", (file_ids,))
        return affected

    def record_file(self, place_id: int, path: Path, *, size_bytes: int, created_at: datetime | None,
                    modified_at: datetime | None, owner: str | None, state: str, note: str | None = None,
                    content_id: int | None = None, author: str | None = None, title: str | None = None,
                    revision: str | None = None, doc_number: str | None = None, doc_date: datetime | None = None,
                    date_source: str = "unknown", accessed_at: datetime | None = None) -> int:
        """Write down a file as just found, and return its id. A path the place had before keeps its id."""
        return self._conn.execute(
            "INSERT INTO files (place_id, path, size_bytes, created_at, modified_at, owner, state, note, content_id, "
            "author, title, revision, doc_number, doc_date, date_source, accessed_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (place_id, path) DO UPDATE SET size_bytes = EXCLUDED.size_bytes, "
            "created_at = EXCLUDED.created_at, modified_at = EXCLUDED.modified_at, owner = EXCLUDED.owner, "
            "state = EXCLUDED.state, note = EXCLUDED.note, content_id = EXCLUDED.content_id, "
            "author = EXCLUDED.author, title = EXCLUDED.title, revision = EXCLUDED.revision, "
            "doc_number = EXCLUDED.doc_number, doc_date = EXCLUDED.doc_date, date_source = EXCLUDED.date_source, "
            "accessed_at = COALESCE(EXCLUDED.accessed_at, files.accessed_at), "
            "relations_due = files.relations_due OR files.content_id IS DISTINCT FROM EXCLUDED.content_id "
            "OR files.state IS DISTINCT FROM EXCLUDED.state "
            "RETURNING id",
            (place_id, str(path), size_bytes, created_at, modified_at, owner, state, note, content_id, author, title,
             revision, doc_number, doc_date, date_source, accessed_at)).fetchone()[0]

    def missing_contents(self, place_id: int, seen: set[Path]) -> set[int]:
        """The contents whose copy in this place is not in `seen` and has not been marked removed yet."""
        return {row[0] for row in self._conn.execute(
            "SELECT content_id FROM files WHERE place_id = %s AND state <> 'removed' AND content_id IS NOT NULL "
            "AND path <> ALL(%s::text[])", (place_id, [str(path) for path in seen]))}

    def mark_missing(self, place_id: int, seen: set[Path]) -> int:
        """End a scan: every file of the place not in `seen` becomes removed, and the place notes the time.

        Returns how many files became removed. A file removed at an earlier scan is not counted again.
        """
        removed = self._conn.execute(
            "UPDATE files SET state = 'removed' WHERE place_id = %s AND state <> 'removed' "
            "AND path <> ALL(%s::text[])", (place_id, [str(path) for path in seen])).rowcount
        self._conn.execute("UPDATE places SET scanned_at = now() WHERE id = %s", (place_id,))
        return removed

    def mark_removed(self, file_id: int | None, note: str) -> None:
        """Mark a file removed at once, with why, and queue its content for the search index."""
        with self._conn.transaction():
            row = self._conn.execute(
                "UPDATE files SET state = 'removed', note = %s WHERE id = %s RETURNING content_id",
                (note, file_id)).fetchone()
            if row and row[0] is not None:
                queue_contents(self._catalogue, [row[0]])

    def forget_place(self, name: str) -> int:
        """Remove a scanned place and the files recorded in it from the catalogue, and return how many file rows went.

        Only the catalogue's rows go. No file on disk is touched (N1.5), and the contents the files held stay, which is
        harmless. Runs under the scan lock, so it raises ScanRunningError at once while a scan runs. Raises
        UnknownPlaceError when no scanned place has that name.
        """
        with self._conn.transaction():
            self.take_scan_lock()
            row = self._conn.execute("SELECT id FROM places WHERE name = %s AND kind <> 'app'", (name,)).fetchone()
            if row is None:
                raise UnknownPlaceError(f"no place called '{name}'")
            affected = self._contents_of_place(row[0])
            keep_access(self._catalogue, affected)  # what decides who may open them once the place is gone
            removed = self._conn.execute("DELETE FROM files WHERE place_id = %s", (row[0],)).rowcount
            self._conn.execute("DELETE FROM places WHERE id = %s", (row[0],))
            queue_contents(self._catalogue, affected)
        return removed

    def set_place_access(self, name: str, principals: list[str]) -> int:
        """Who may open the files in a place, by principal ("*" for everyone); the app's own place counts too, by
        its name. Queues the search changes it makes in the same transaction, and returns how many contents they
        touch. Raises UnknownPlaceError when no place has that name."""
        with self._conn.transaction():
            row = self._conn.execute("SELECT id FROM places WHERE name = %s", (name,)).fetchone()
            if row is None:
                raise UnknownPlaceError(f"no place called '{name}'")
            self._conn.execute("UPDATE places SET acl_principals = %s WHERE id = %s", (sorted(set(principals)), row[0]))
            affected = self._contents_of_place(row[0])
            queue_contents(self._catalogue, affected)
        return len(affected)

    def _contents_of_place(self, place_id: int) -> set[int]:
        """The contents with a file in the place, whatever its state, and those whose last copies were there."""
        return {r[0] for r in self._conn.execute(
            "SELECT content_id FROM files WHERE place_id = %s AND content_id IS NOT NULL "
            "UNION SELECT id FROM contents WHERE %s = ANY(last_place_ids)", (place_id, place_id))}

    def places(self) -> list[tuple[str, PlaceKind]]:
        """The name and kind of each scanned place, by name; never the app's place, which is not storage."""
        return self._conn.execute("SELECT name, kind FROM places WHERE kind <> 'app' ORDER BY name").fetchall()

    def place_roots(self) -> dict[str, str]:
        """Each scanned place's folder, by name; never the app's place, which has none."""
        return dict(self._conn.execute("SELECT name, root FROM places WHERE kind <> 'app'").fetchall())

    def copies_of(self, content_id: int) -> list[FileRow]:
        """The files in the scanned places that hold this content, by place and path."""
        rows = self._conn.execute(_FILE + " WHERE p.kind <> 'app' AND f.state = 'active' AND f.content_id = %s "
                                  "ORDER BY p.name, f.path", (content_id,)).fetchall()
        return [_file_row(row) for row in rows]

    def files(self, states: tuple[str, ...] = ("active",)) -> list[FileRow]:
        """The files in these states, by place and path. Never those added in the app: they are not storage."""
        rows = self._conn.execute(_FILE + " WHERE p.kind <> 'app' AND f.state = ANY(%s) ORDER BY p.name, f.path",
                                  (list(states),)).fetchall()
        return [_file_row(row) for row in rows]


def _file_row(row: tuple) -> FileRow:
    """A FileRow from a row of _FILE; the fields the content fingerprint leaves out come sorted by name."""
    left_out = tuple(sorted((row[20] or {}).items()))
    return FileRow(*row[:3], Path(row[3]), *row[4:20], left_out, *row[21:])


def _refuse_overlap(root: Path, other: str, other_root: Path) -> None:
    """Raise OverlappingPlaceError if the folder is, lies inside or holds the other place's folder."""
    inside, holds = _within(root, other_root), _within(other_root, root)
    if inside and holds:
        raise OverlappingPlaceError(f"{root} is already scanned as the place '{other}'")
    if inside:
        raise OverlappingPlaceError(f"{root} is inside the place '{other}' ({other_root}), "
                                    "so its files would be counted twice")
    if holds:
        raise OverlappingPlaceError(f"{root} holds the place '{other}' ({other_root}), "
                                    "so its files would be counted twice")


def _same_folder(folder: Path, other: Path) -> bool:
    """Whether two paths are the same folder."""
    return _within(folder, other) and _within(other, folder)


def _within(folder: Path, other: Path) -> bool:
    """Whether the folder is the other folder or lies inside it: compared on disk when both can be looked at, so
    letter case and firmlinks do not matter, and by path when either cannot, such as a place's folder deleted since."""
    there = _identity(other)
    if there is None or _identity(folder) is None:
        return folder.is_relative_to(other)
    return any(_identity(step) == there for step in (folder, *folder.parents))


def _identity(folder: Path) -> tuple[int, int] | None:
    """What a folder is on disk, its device and inode, however its path is written; None when it cannot be looked at."""
    try:
        st = folder.stat()
    except OSError:
        return None
    return st.st_dev, st.st_ino
