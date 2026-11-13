"""The bin (8.6) and the pointers left in a copy's place (8.5).

Clean-up never deletes outright. A file it takes out of storage is moved into <data>/bin/<mark id>/, where it waits,
and can be restored, until its time is over: then it is purged. A copy waits as long as the admin's setting for
copies and empty files says (30 days unless changed), an original replaced by a smaller version as long as the
setting for those says (90 days): that one exists nowhere else in full quality. A copy leaves a pointer in its
place: a small web page naming the copy that was kept, with a link to it, so whoever looks for it finds that one.
"""

from __future__ import annotations

import errno
import html
import json
import os
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from psycopg.types.json import Jsonb

from ffdrive.core.catalogue import Catalogue
from ffdrive.cleanup.marks import REPLACING, CleanupRefused, Mark, Marks
from ffdrive.core.probe import sha256_of

BIN_DAYS = {"copies": 30, "replaced": 90}  # how long the bin keeps a file of each kind, until the admin says otherwise
MAX_DAYS = 3650
POINTER_SUFFIX = ".ffdrive.html"  # a pointer is named after the file it stands for, with this ending
_SETTING = {"copy": "copies", "replaced": "replaced"}  # a bin entry's kind -> its setting


@dataclass(frozen=True)
class BinEntry:
    """A file in the bin: the mark that put it there, where it was, where it waits, and until when."""

    mark_id: int
    kind: str  # copy (a copy or an empty file) or replaced (an original replaced by a smaller version)
    path: Path  # where it was
    place_name: str
    bin_path: Path
    pointer_path: Path | None  # the pointer left in its place
    placed_path: Path | None  # the smaller version put in its place
    placed_sha256: str | None  # that smaller version's SHA-256, when it is a file made in the original's place
    size_bytes: int
    sha256: str | None  # None for an empty file
    binned_at: datetime
    keep_until: datetime  # when it is purged, by the setting for its kind as it is now


_ENTRY = ("SELECT b.mark_id, b.kind, b.path, m.place_name, b.bin_path, b.pointer_path, b.placed_path, b.placed_sha256, "
          "b.size_bytes, b.sha256, b.binned_at FROM cleanup_bin b JOIN cleanup_marks m ON m.id = b.mark_id")
_HELD = " WHERE b.restored_at IS NULL AND b.purged_at IS NULL"


# --- settings ------------------------------------------------------------------------------------------------------

def bin_days(catalogue: Catalogue) -> dict[str, int]:
    """How many days the bin keeps copies and empty files ("copies"), and replaced originals ("replaced")."""
    row = catalogue.connection.execute("SELECT value FROM settings WHERE name = 'bin_days'").fetchone()
    return BIN_DAYS | (row[0] if row else {})


def set_bin_days(catalogue: Catalogue, *, copies: int | None = None, replaced: int | None = None) -> dict[str, int]:
    """Change how long the bin keeps files; what is in it already follows too. Raises ValueError for a number of days
    outside 1 to MAX_DAYS, and then changes nothing."""
    days = bin_days(catalogue) | {name: value for name, value in (("copies", copies), ("replaced", replaced))
                                  if value is not None}
    if not all(isinstance(value, int) and 1 <= value <= MAX_DAYS for value in days.values()):
        raise ValueError(f"the bin keeps files between 1 and {MAX_DAYS} days")
    catalogue.connection.execute(
        "INSERT INTO settings (name, value) VALUES ('bin_days', %s) ON CONFLICT (name) DO UPDATE SET value = "
        "EXCLUDED.value", (Jsonb(days),))
    return days


# --- what the bin holds --------------------------------------------------------------------------------------------

def held(catalogue: Catalogue) -> list[BinEntry]:
    """What the bin holds now, the first put there first."""
    days = bin_days(catalogue)
    rows = catalogue.connection.execute(_ENTRY + _HELD + " ORDER BY b.binned_at, b.mark_id").fetchall()
    return [_entry(row, days) for row in rows]


def held_bytes(catalogue: Catalogue) -> int:
    """The space the bin holds: none of it is free until its files are purged."""
    return catalogue.connection.execute(
        "SELECT COALESCE(sum(size_bytes), 0)::bigint FROM cleanup_bin b" + _HELD).fetchone()[0]


def placed_bytes(catalogue: Catalogue) -> int:
    """The space the smaller versions clean-up put in storage take, in the places of recordings it replaced: ffdrive's
    own data, which the scanner leaves out of the places' files."""
    rows = catalogue.connection.execute(
        "SELECT placed_path FROM cleanup_bin WHERE placed_path IS NOT NULL AND placed_sha256 IS NULL "
        "AND restored_at IS NULL").fetchall()
    return sum(f.stat().st_size for (placed,) in rows for f in Path(placed).rglob("*") if f.is_file())


def bin_file(data_dir: Path, mark: Mark) -> Path:
    """Where a mark's file waits in the bin."""
    return Path(data_dir).resolve() / "bin" / str(mark.id) / mark.path.name


# --- putting a file in the bin -------------------------------------------------------------------------------------

def move(src: Path, dest: Path) -> None:
    """Move a file, on the same disk by renaming it; to another disk by copying it whole, then removing it."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dest)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        shutil.copy2(src, dest)
        if dest.stat().st_size != src.stat().st_size:
            dest.unlink()
            raise OSError(errno.EIO, "the copy is not whole", str(dest)) from error
        src.unlink()


def record(catalogue: Catalogue, mark: Mark, kind: str, binned: Path, now: datetime, *,
           pointer: Path | None = None, placed: Path | None = None, placed_sha256: str | None = None) -> BinEntry:
    """Remember that a mark's file waits in the bin. Recording it again, as a run picking up where the one before
    stopped does, changes nothing."""
    catalogue.connection.execute(
        "INSERT INTO cleanup_bin (mark_id, kind, path, bin_path, pointer_path, placed_path, placed_sha256, size_bytes, "
        "sha256, binned_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (mark_id) DO NOTHING",
        (mark.id, kind, str(mark.path), str(binned), str(pointer) if pointer else None,
         str(placed) if placed else None, placed_sha256, binned.stat().st_size, mark.sha256, now))
    row = catalogue.connection.execute(_ENTRY + " WHERE b.mark_id = %s", (mark.id,)).fetchone()
    return _entry(row, bin_days(catalogue))


def write_pointer(mark: Mark, kept_place: str | None, binned_at: datetime, keep_until: datetime,
                  saved_with: tuple[tuple[str, str | None], ...] = (), *,
                  kept_target: Path | None = None, offset_s: float | None = None,
                  end_s: float | None = None) -> Path:
    """Leave a pointer in a copy's or verified sub-clip's place: a web page saying it was cleaned up, naming the file
    kept, with a link to it (at `#t=<offset_s>` for a sub-clip), and until when it can be restored (8.5)."""
    from ffdrive.core.readable import span

    pointer = mark.path.with_name(mark.path.name + POINTER_SUFFIX)
    kept = kept_target or mark.keep_path
    name = html.escape(mark.path.name)
    where = f" in {html.escape(kept_place)}" if kept_place else ""
    fields = "".join(f"<li>{html.escape(field)}: {html.escape(value or '')}</li>" for field, value in saved_with)
    saved = (f"<p>It was saved with these details, which the copy kept has otherwise:</p><ul>{fields}</ul>\n"
             if fields else "")
    payload: dict[str, object] = {
        "mark": mark.id,
        "file": str(mark.path),
        "kept": str(kept),
        "cleaned_up": binned_at.isoformat(),
        "restore_until": keep_until.isoformat(),
        "saved_with": dict(saved_with),
    }
    href = kept.as_uri()
    if offset_s is not None:
        payload["offset_s"] = offset_s
        if end_s is not None:
            payload["end_s"] = end_s
        href = f"{href}#t={int(offset_s)}"
        window = span(offset_s, end_s) if end_s is not None else f"{int(offset_s)}s"
        lead = (
            f"It was a verified sub-clip of a longer recording that is kept: "
            f'<a href="{html.escape(href)}">{html.escape(str(kept))}</a>{where} (at {html.escape(window)}). '
            f"Open that one to jump straight to this segment."
        )
    else:
        lead = (
            f"It was a copy of a file that is kept: "
            f'<a href="{html.escape(href)}">{html.escape(str(kept))}</a>{where}. '
            f"Open that one: it has the same content."
        )
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    pointer.write_text(
        f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>{name}: the copy kept is elsewhere</title></head>
<body>
<h1>{name} was cleaned up</h1>
<p>{lead}</p>
{saved}<p>Cleaned up by ffdrive on {binned_at:%d %B %Y}. Until {keep_until:%d %B %Y}, the storage admin can put it
back.</p>
<script type="application/json" id="ffdrive-pointer">{data}</script>
</body>
</html>
""", encoding="utf-8")
    return pointer


# --- restoring -----------------------------------------------------------------------------------------------------

def restore(catalogue: Catalogue, ids: list[int], by_whom: str, now: datetime) -> list[Mark]:
    """Put these marks' files back where they were, from the bin, and take away what clean-up left in their place:
    the pointer, or the smaller version. Each is checked before any is touched: a mark with nothing in the bin, or a
    file whose place another file took meanwhile, is refused with CleanupRefused. Who may find it in search follows."""
    from ffdrive.search.outbox import queue_contents  # here: outbox uses the modules this one uses

    marks = Marks(catalogue)
    entries = [(_held_entry(catalogue, mark_id), marks.get(mark_id)) for mark_id in ids]
    for entry, mark in entries:
        _check_place_free(entry, mark)
    for entry, mark in entries:
        _take_away_what_stood_in(entry, mark)
        move(entry.bin_path, entry.path)
        _remove_empty(entry.bin_path.parent)
        with catalogue.transaction():
            catalogue.connection.execute("UPDATE cleanup_bin SET restored_at = %s WHERE mark_id = %s", (now, mark.id))
            row = catalogue.connection.execute(
                "UPDATE files SET state = 'active', note = NULL WHERE id = %s AND state = 'binned' RETURNING content_id",
                (mark.file_id,)).fetchone()
            marks.set_status(mark.id, "restored", by_whom, {"path": str(entry.path)})
            if row and row[0] is not None:
                queue_contents(catalogue, [row[0]])
    return [marks.get(mark_id) for mark_id in ids]


def _held_entry(catalogue: Catalogue, mark_id: int) -> BinEntry:
    row = catalogue.connection.execute(_ENTRY + _HELD + " AND b.mark_id = %s", (mark_id,)).fetchone()
    if row is None:
        raise CleanupRefused(f"mark {mark_id} has nothing in the bin to restore")
    return _entry(row, bin_days(catalogue))


def _check_place_free(entry: BinEntry, mark: Mark) -> None:
    """The file's place must hold nothing, or only the smaller version clean-up made there."""
    ours = entry.placed_sha256 is not None and entry.path == entry.placed_path
    if (entry.path.exists() or entry.path.is_symlink()) and not (ours and sha256_of(entry.path) == entry.placed_sha256):
        raise CleanupRefused(f"{entry.path.name}: something else is in its place now: move it away first")
    if not entry.bin_path.is_file():
        raise CleanupRefused(f"{entry.path.name} is no longer in the bin: {entry.bin_path}")


def _take_away_what_stood_in(entry: BinEntry, mark: Mark) -> None:
    """Remove what clean-up left in the file's place, only when it is still what clean-up left there."""
    from ffdrive.processing.package import package_sha256  # here: the package module is heavy

    if entry.pointer_path is not None:
        entry.pointer_path.unlink(missing_ok=True)
    if entry.placed_path is None:
        return
    if mark.level in REPLACING and entry.placed_path.is_dir() and package_sha256(entry.placed_path) == mark.sha256:
        shutil.rmtree(entry.placed_path)  # ffdrive keeps its own copy of the smaller version
    elif entry.placed_sha256 is not None and entry.placed_path.is_file():
        entry.placed_path.unlink()  # checked in _check_place_free: the smaller file made there; it can be made again


# --- purging -------------------------------------------------------------------------------------------------------

def purge_due(catalogue: Catalogue, now: datetime, by_whom: str) -> list[BinEntry]:
    """Delete for good what has waited in the bin as long as its setting says. Its mark's history says so (N1.4)."""
    marks = Marks(catalogue)
    gone = []
    for entry in held(catalogue):
        if entry.keep_until > now:
            continue
        entry.bin_path.unlink(missing_ok=True)
        _remove_empty(entry.bin_path.parent)
        with catalogue.transaction():
            catalogue.connection.execute("UPDATE cleanup_bin SET purged_at = %s WHERE mark_id = %s",
                                         (now, entry.mark_id))
            catalogue.connection.execute(
                "UPDATE files SET state = 'removed', note = 'purged from the bin' FROM cleanup_marks m "
                "WHERE m.id = %s AND files.id = m.file_id AND files.state = 'binned'", (entry.mark_id,))
            marks.note(entry.mark_id, "purged", by_whom, {"path": str(entry.path), "kept_until": str(entry.keep_until)})
        gone.append(entry)
    return gone


def _remove_empty(folder: Path) -> None:
    try:
        folder.rmdir()
    except OSError:  # not empty, or gone already
        pass


def _entry(row: tuple, days: dict[str, int]) -> BinEntry:
    (mark_id, kind, path, place_name, binned, pointer, placed, placed_sha256, size_bytes, sha256, binned_at) = row
    return BinEntry(mark_id, kind, Path(path), place_name, Path(binned), Path(pointer) if pointer else None,
                    Path(placed) if placed else None, placed_sha256, size_bytes, sha256, binned_at,
                    binned_at + timedelta(days=days[_SETTING[kind]]))
