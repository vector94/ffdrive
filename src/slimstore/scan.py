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
from slimstore.content import CURRENT_METHODS, content_fingerprint
from slimstore.inventory import Inventory, PlaceRefused
from slimstore.kinds import content_kind
from slimstore.large import MEDIA_INFO_VERSION, inspect_media
from slimstore.models import PRESENT_STATES, FileRow, PlaceKind, ScanReport
from slimstore.probe import sha256_of

_REVISION = re.compile(
    r"(?<![a-z0-9])rev(?:ision)?(?:[ ._-]([a-z0-9]{1,3})|([a-z]|\d{1,3}))(?![a-z0-9])"
    r"|[ _-]v(\d+(?:\.\d+)?)(?![a-z0-9])|(?<![a-z0-9])(r\d+[a-z])(?![a-z0-9])",
    re.IGNORECASE)

BEHIND_A_FOLDER = "its folder cannot be opened"  # a file seen earlier inside a folder that can no longer be opened

_Found = tuple[Path, FileRow | None, dict[str, Any]]  # a file, what the last scan recorded there, what is recorded now


def revision_from_name(name: str) -> str | None:
    """The revision a file's name gives, such as B for "Roadmap rev B.pdf", or None. The extension is left out."""
    match = _REVISION.search(Path(name).stem)
    return next(group for group in match.groups() if group).upper() if match else None


def scan_place(catalogue: Catalogue, root: Path, *, name: str, kind: PlaceKind | None = None) -> ScanReport:
    """Record every file in the folder and its subfolders as the place `name`, in one transaction.

    A new place takes the kind given, or "folder"; a known place keeps its kind unless one is given. A known place is
    scanned at its folder as first written, even when the folder is given in other letter case or through a firmlink.
    Files gone since the last scan become removed. Names starting with "." and symbolic links are left out, and links
    are never followed. A subfolder that cannot be opened is listed in the report, not stored, and the files seen in
    it earlier stay, unreadable. A folder that cannot be opened at all raises its OSError and changes nothing; a
    missing one raises NotADirectoryError. A place the catalogue refuses raises a PlaceRefused (see
    Inventory.ensure_place), and so does a scan asked for while another one runs, in this process or another
    (ScanRunningError): it never waits.
    """
    root = Path(root)
    if not root.is_dir():
        raise NotADirectoryError(f"no such folder: {root}")
    root = root.resolve()
    inventory = Inventory(catalogue)
    files: list[_Found] = []
    unopened: list[tuple[Path, str]] = []
    with catalogue.transaction():
        inventory.take_scan_lock()  # first, so a second scan is refused before it waits on anything
        place_id = inventory.ensure_place(name, kind, root)
        root = inventory.root_of(place_id)  # the same folder, as first written, so each file keeps its path
        for path, st in _walk(root, unopened):
            known = inventory.known_file(place_id, path)
            details = _look_at(path, st, known, inventory)
            inventory.record_file(place_id, path, **details)
            files.append((path, known, details))
        for folder, _ in unopened:  # what was seen in it is probably still there: unreadable, not removed
            for row in inventory.files_under(place_id, folder, PRESENT_STATES):
                details = _as_recorded(row) | {"state": "unreadable", "note": BEHIND_A_FOLDER}
                inventory.record_file(place_id, row.path, **details)
                files.append((row.path, row, details))
        removed = inventory.mark_missing(place_id, {path for path, _, _ in files})
    return _report(place_id, name, files, unopened, removed)


def why_not_scanned(error: PlaceRefused | OSError) -> str:
    """What to tell the admin when scan_place refuses the place or cannot open its folder. The command line and the
    app both say this, so they always say the same."""
    if isinstance(error, OSError) and error.filename:
        return f"cannot open: {error.filename}: {error.strerror}"
    return str(error)  # a refusal, or "no such folder: …"


def _walk(root: Path, unopened: list[tuple[Path, str]]) -> Iterator[tuple[Path, os.stat_result]]:
    """Every regular file under the folder, with its details.

    Each subfolder that cannot be opened goes in `unopened` with the reason, and nothing in it is looked at. One whose
    names can be listed but whose entries cannot be looked at counts as one that cannot be opened. A subfolder gone
    since it was listed is skipped. When the folder itself cannot be opened, its OSError is raised.
    """
    errors: list[OSError] = []
    for folder, subfolders, names in os.walk(root, onerror=errors.append, followlinks=False):
        subfolders[:] = sorted(sub for sub in subfolders if not sub.startswith("."))
        try:
            entries = _entries(Path(folder), names)
        except OSError as error:
            if Path(folder) == root:  # name the folder, not the entry inside it that could not be looked at
                raise OSError(error.errno, error.strerror, folder) from error
            subfolders[:] = []
            unopened.append((Path(folder), error.strerror or str(error)))
            continue
        for path, st in entries:
            if stat.S_ISREG(st.st_mode):  # not a symbolic link, pipe or device
                yield path, st
    for error in errors:
        if error.filename is None or Path(error.filename) == root:
            raise error  # rather than mark every file of the place removed
        if not isinstance(error, FileNotFoundError):
            unopened.append((Path(error.filename), error.strerror or str(error)))
    unopened.sort()


def _entries(folder: Path, names: list[str]) -> list[tuple[Path, os.stat_result]]:
    """The details of each entry of a listed folder, hidden ones left out. Raises OSError if one cannot be looked at."""
    entries = []
    for name in sorted(names):
        if name.startswith("."):
            continue
        try:
            entries.append((folder / name, (folder / name).lstat()))
        except FileNotFoundError:  # gone since the folder was listed
            continue
    return entries


def _look_at(path: Path, st: os.stat_result, known: FileRow | None, inventory: Inventory) -> dict[str, Any]:
    """What to record about a file: its details, and its content unless it is empty or cannot be read."""
    details = _common_details(st) | {"revision": revision_from_name(path.name)}
    if st.st_size == 0:
        return details | {"state": "empty"}
    if (known is not None and known.state != "removed" and known.note != BEHIND_A_FOLDER
            and known.content_id is not None
            and (known.size_bytes, known.modified_at) == (st.st_size, details["modified_at"])):
        if known.content_method not in CURRENT_METHODS:  # 内容指纹还没有算，或者是旧方法算的
            inventory.set_content_fingerprint(known.content_id, content_fingerprint(path, known.sha256))
        if (known.media_info or {}).get("v") != MEDIA_INFO_VERSION:
            inventory.set_media_info(known.content_id, inspect_media(path, content_kind(path)))
        return details | {"state": known.state, "note": known.note, "content_id": known.content_id,
                          "author": known.author, "title": known.title}  # unchanged since the last scan: not read
    kind = content_kind(path)
    try:
        sha256 = sha256_of(path)
        author, title, problem = _read_pdf(path) if kind == "pdf" else (None, None, None)
    except OSError as error:
        return details | {"state": "unreadable", "note": error.strerror or str(error)}
    content_id = inventory.upsert_content(sha256, kind, st.st_size)
    if inventory.content_method(content_id) not in CURRENT_METHODS:  # 同样的字节已经算过就不再算
        inventory.set_content_fingerprint(content_id, content_fingerprint(path, sha256))
    if (inventory.media_info(content_id) or {}).get("v") != MEDIA_INFO_VERSION:
        inventory.set_media_info(content_id, inspect_media(path, kind))
    return details | {"state": "unreadable" if problem else "active", "note": problem, "author": author,
                      "title": title, "content_id": content_id}


def _common_details(st: os.stat_result) -> dict[str, Any]:
    """The size, owner and dates (in UTC) of a file or folder."""
    return {"size_bytes": st.st_size, "owner": _owner(st.st_uid),
            "created_at": _utc(getattr(st, "st_birthtime", st.st_ctime)), "modified_at": _utc(st.st_mtime)}


def _as_recorded(row: FileRow) -> dict[str, Any]:
    """A file's details as they were last recorded."""
    return {"size_bytes": row.size_bytes, "created_at": row.created_at, "modified_at": row.modified_at,
            "owner": row.owner, "state": row.state, "note": row.note, "content_id": row.content_id,
            "author": row.author, "title": row.title, "revision": row.revision}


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
    """A detail as text the database can store, or None when it is blank. NUL characters are dropped, and each
    character that cannot be written as UTF-8, such as half of a broken character pair, becomes "?"."""
    text = (value or "").replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    return text.strip() or None


def _owner(uid: int) -> str:
    """The name of the user with this id, or the id itself when this computer does not know it."""
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def _utc(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def _report(place_id: int, name: str, files: list[_Found], unopened: list[tuple[Path, str]],
            removed: int) -> ScanReport:
    """The totals of a scan: every file present counts, in whatever state. A file is new if the last scan did not
    see it, changed if its content or state differ."""
    new = changed = 0
    by_kind: dict[str, tuple[int, int]] = {}
    for path, known, details in files:
        if known is None or known.state == "removed":
            new += 1
        elif (known.content_id, known.state) != (details.get("content_id"), details["state"]):
            changed += 1
        kind = content_kind(path)
        count, size = by_kind.get(kind, (0, 0))
        by_kind[kind] = (count + 1, size + details["size_bytes"])
    states = [details["state"] for _, _, details in files]
    return ScanReport(place_id=place_id, place_name=name, files=len(files), new=new, changed=changed, removed=removed,
                      empty=states.count("empty"), unreadable=states.count("unreadable"),
                      total_bytes=sum(size for _, size in by_kind.values()), by_kind=by_kind,
                      unopened_folders=unopened)
