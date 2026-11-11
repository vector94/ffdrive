"""Scanning a place: every file in its folder, with its owner, dates, revision and fingerprint.

Scanning only reads. Nothing in the folder is changed, moved or deleted.
"""

from __future__ import annotations

import os
import pwd
import re
import stat
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pymupdf

from slimstore.catalogue import Catalogue
from slimstore.inventory import Inventory
from slimstore.kinds import PDF_TYPES, RECORDING_TYPES
from slimstore.models import FileRow, PlaceKind, ScanReport
from slimstore.probe import sha256_of

_REVISION = re.compile(
    r"\brev(?:ision)?(?:[ ._-]([a-z0-9]{1,3})|([a-z]|\d{1,3}))\b|[ _-]v(\d+(?:\.\d+)?)\b|\b(r\d+[a-z])\b",
    re.IGNORECASE)

FOLDER_NOTE = "this folder cannot be opened"  # a subfolder that cannot be opened: its note starts with this
BEHIND_A_FOLDER = "its folder cannot be opened"  # the note of a file seen earlier inside such a subfolder
_PRESENT = ("active", "empty", "unreadable")

_Found = tuple[Path, FileRow | None, dict[str, Any]]  # a file, what the last scan recorded there, what is recorded now


def revision_from_name(name: str) -> str | None:
    """The revision a file's name gives, such as B for "Roadmap rev B.pdf", or None. The extension is left out."""
    match = _REVISION.search(Path(name).stem)
    return next(group for group in match.groups() if group).upper() if match else None


def scan_place(catalogue: Catalogue, root: Path, *, name: str, kind: PlaceKind | None = None) -> ScanReport:
    """Record every file in the folder and its subfolders as the place `name`, in one transaction.

    A new place takes the kind given, or "folder"; a known place keeps its kind unless one is given. Files gone since
    the last scan become removed. Names starting with "." and symbolic links are left out, and links are never
    followed. A subfolder that cannot be opened is reported as unreadable, and the files seen in it earlier stay,
    unreadable. A folder that cannot be opened at all raises its OSError and changes nothing; a missing one raises
    NotADirectoryError.
    """
    root = Path(root)
    if not root.is_dir():
        raise NotADirectoryError(f"no such folder: {root}")
    root = root.resolve()
    inventory = Inventory(catalogue)
    files: list[_Found] = []
    folders: list[Path] = []  # the subfolders that cannot be opened
    kept: set[Path] = set()  # subfolders inside those, reported at an earlier scan: they stay as they were
    with catalogue.transaction():
        place_id = inventory.ensure_place(name, kind, root)
        reported = [row for row in inventory.files_under(place_id, root, ("unreadable",)) if _is_folder(row)]
        for path, st, problem in _walk(root):
            if problem is None:
                known = inventory.known_file(place_id, path)
                files.append((path, known, _look_at(path, st, known, inventory)))
                continue
            folders.append(path)
            inventory.record_file(place_id, path, **_folder_details(st, problem))
            for row in inventory.files_under(place_id, path, _PRESENT):  # probably still there: not removed
                if _is_folder(row):
                    kept.add(row.path)
                else:
                    files.append((row.path, row, _as_recorded(row) | {"state": "unreadable", "note": BEHIND_A_FOLDER}))
        for path, _, details in files:
            inventory.record_file(place_id, path, **details)
        seen = {path for path, _, _ in files} | set(folders) | kept
        for row in reported:
            if row.path not in seen:  # it can be opened again, or is gone; it was never a file, so not "removed"
                inventory.record_file(place_id, row.path, **(_as_recorded(row) | {"state": "removed"}))
        removed = inventory.mark_missing(place_id, seen)
    return _report(place_id, name, files, len(folders), removed)


def _walk(root: Path) -> Iterator[tuple[Path, os.stat_result, str | None]]:
    """Every regular file under the folder with its details, then every subfolder that cannot be opened, with why."""
    errors: list[OSError] = []
    for folder, subfolders, names in os.walk(root, onerror=errors.append, followlinks=False):
        subfolders[:] = sorted(sub for sub in subfolders if not sub.startswith("."))
        for name in sorted(names):
            if name.startswith("."):
                continue
            path = Path(folder, name)
            try:
                st = path.lstat()
            except FileNotFoundError:  # gone since the folder was listed
                continue
            if stat.S_ISREG(st.st_mode):  # not a symbolic link, pipe or device
                yield path, st, None
    for error in errors:
        if error.filename is None or Path(error.filename) == root:
            raise error  # rather than mark every file of the place removed
        folder = Path(error.filename)
        yield folder, folder.lstat(), error.strerror or str(error)


def _look_at(path: Path, st: os.stat_result, known: FileRow | None, inventory: Inventory) -> dict[str, Any]:
    """What to record about a file: its details, and its content unless it is empty or cannot be read."""
    details = _common_details(st) | {"revision": revision_from_name(path.name)}
    if st.st_size == 0:
        return details | {"state": "empty"}
    if (known is not None and known.state != "removed" and known.note != BEHIND_A_FOLDER
            and known.content_id is not None
            and (known.size_bytes, known.modified_at) == (st.st_size, details["modified_at"])):
        return details | {"state": known.state, "note": known.note, "content_id": known.content_id,
                          "author": known.author, "title": known.title}  # unchanged since the last scan: not read
    kind = _kind(path)
    try:
        sha256 = sha256_of(path)
        author, title, problem = _read_pdf(path) if kind == "pdf" else (None, None, None)
    except OSError as error:
        return details | {"state": "unreadable", "note": error.strerror or str(error)}
    return details | {"state": "unreadable" if problem else "active", "note": problem, "author": author,
                      "title": title, "content_id": inventory.upsert_content(sha256, kind, st.st_size)}


def _common_details(st: os.stat_result) -> dict[str, Any]:
    """The size, owner and dates (in UTC) of a file or folder."""
    return {"size_bytes": st.st_size, "owner": _owner(st.st_uid),
            "created_at": _utc(getattr(st, "st_birthtime", st.st_ctime)), "modified_at": _utc(st.st_mtime)}


def _folder_details(st: os.stat_result, problem: str) -> dict[str, Any]:
    """What to record about a subfolder that cannot be opened: no bytes, and why."""
    return _common_details(st) | {"size_bytes": 0, "state": "unreadable", "note": f"{FOLDER_NOTE}: {problem}"}


def _as_recorded(row: FileRow) -> dict[str, Any]:
    """A file's details as they were last recorded."""
    return {"size_bytes": row.size_bytes, "created_at": row.created_at, "modified_at": row.modified_at,
            "owner": row.owner, "state": row.state, "note": row.note, "content_id": row.content_id,
            "author": row.author, "title": row.title, "revision": row.revision}


def _is_folder(row: FileRow) -> bool:
    """Whether a row stands for a subfolder that could not be opened, rather than for a file."""
    return row.state == "unreadable" and (row.note or "").startswith(FOLDER_NOTE)


def _read_pdf(path: Path) -> tuple[str | None, str | None, str | None]:
    """A PDF's author and title, and why it cannot be opened if it cannot."""
    try:
        doc = pymupdf.open(path)
    except pymupdf.FileDataError:
        return None, None, "not a PDF, or damaged"
    with doc:
        if doc.needs_pass:
            return None, None, "password-protected"
        metadata = doc.metadata or {}
        return _text(metadata.get("author")), _text(metadata.get("title")), None


def _text(value: str | None) -> str | None:
    """A detail as text, or None when it is blank."""
    return (value or "").strip() or None


def _kind(path: Path) -> str:
    """The kind of content, from the file's extension: pdf, pptx, recording or other."""
    suffix = path.suffix.lower()
    if suffix in PDF_TYPES:
        return "pdf"
    if suffix == ".pptx":
        return "pptx"
    return "recording" if suffix in RECORDING_TYPES else "other"


def _owner(uid: int) -> str:
    """The name of the user with this id, or the id itself when this computer does not know it."""
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def _utc(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def _report(place_id: int, name: str, files: list[_Found], folders: int, removed: int) -> ScanReport:
    """The totals of a scan: every file present counts, in whatever state; a subfolder that cannot be opened counts
    as unreadable only. A file is new if the last scan did not see it, changed if its content or state differ."""
    new = changed = 0
    by_kind: dict[str, tuple[int, int]] = {}
    for path, known, details in files:
        if known is None or known.state == "removed":
            new += 1
        elif (known.content_id, known.state) != (details.get("content_id"), details["state"]):
            changed += 1
        kind = _kind(path)
        count, size = by_kind.get(kind, (0, 0))
        by_kind[kind] = (count + 1, size + details["size_bytes"])
    states = [details["state"] for _, _, details in files]
    return ScanReport(place_id=place_id, place_name=name, files=len(files), new=new, changed=changed, removed=removed,
                      empty=states.count("empty"), unreadable=states.count("unreadable") + folders,
                      total_bytes=sum(size for _, size in by_kind.values()), by_kind=by_kind)
