"""Scanning a place: every file in its folder, with its owner, dates, revision, document number and fingerprint.

Scanning only reads. Nothing in the folder is changed, moved or deleted.
"""

from __future__ import annotations

import os
import re
import stat
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pymupdf

from ffdrive.core.catalogue import Catalogue
from ffdrive.cleanup import compressed
from ffdrive.cleanup.bin import POINTER_SUFFIX
from ffdrive.reconstruct.reconstruct import SUFFIX as FLAG_SUFFIX
from ffdrive.reconstruct.reconstruct import RebuildError, read_manifest
from ffdrive.storage.content import CURRENT_METHODS, content_fingerprint
from ffdrive.storage.inventory import Inventory, PlaceRefused
from ffdrive.core.kinds import LOCKED_OR_OLD_DECK, NOT_A_DECK, OLD_OFFICE, content_kind
from ffdrive.core.msg import read_msg
from ffdrive.storage.large import MEDIA_INFO_VERSION, inspect_media
from ffdrive.storage.properties import pdf_date
from ffdrive.core.models import PRESENT_STATES, FileRow, PlaceKind, ScanReport
from ffdrive.processing.package import SUFFIX as PACKAGE_SUFFIX
from ffdrive.core.probe import sha256_of

try:
    import pwd  # the computer's user names, on macOS and Linux
except ImportError:  # Windows has none to look a file's owner up in
    pwd = None

_REVISION = re.compile(
    r"(?<![a-z0-9])rev(?:ision)?\.?(?:[ ._-]+(\d{1,3}(?:\.\d{1,3})+|[a-z0-9]{1,3})|([a-z]|\d{1,3}))(?![a-z0-9])"
    r"|[ _-]v(\d+(?:\.\d+)?)(?![a-z0-9])|(?<![a-z0-9])(r\d+[a-z])(?![a-z0-9])",
    re.IGNORECASE)
# A preliminary revision written on its own in a name, such as "_PA1": only in the name of a file with a document
# number, as "PS5" in "Setup PS5.pdf" is more often a product's name.
_PRELIMINARY = re.compile(r"(?<![A-Za-z0-9])(P[A-Z]\d{1,2})(?![A-Za-z0-9])")

# A document number in Ericsson's decimal form, such as "1/155 19-FGC 101 0490": in a file name "_" stands for "/" and
# for spaces. Written in full or not at all: a product name such as "RBS-6000" is no document number.
# A sub-document of a number, such as "1/1551-CSA 113 7720-01" or "…-R1", is a document of its own: its ending is
# kept. A date written after a number, such as "2026-01-20", is neither a part of the number nor a sub-document.
_DOC_NUMBER = re.compile(r"(?<![\d/])(?:(\d{1,4})[/_])?(\d{3}(?:[ _]?\d{1,2})?)-([A-Z]{3})[ _](\d{3})"
                         r"(?:[ _](\d{1,4})(?!-\d{2}-\d{2}))?(?:-([A-Z]?\d{1,3})(?![-\d]))?(?!\d)")
_FOOTER_REVISION = re.compile(
    r"\bUen\s*(?:[,|]\s*)?(?:Rev(?:ision)?\.?\s*)?(P[A-Z]\d+|R\d+[A-Z]{1,2}|[A-Z]{1,2})"
    r"(?=\s*(?:\||,|\d{4}-\d{2}-\d{2}|$))",
    re.IGNORECASE,
)
_OOXML_ESCAPE = re.compile(r"_x[0-9a-fA-F]{4}_")
_CODE = re.compile(r"[A-Z]{2,5}-\d{3,6}")  # such as "ERS-4490": counts only as a whole property field
_NAME_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")  # 2026-01-20
_PPTX_PROPERTIES = "docProps/core.xml"
_MAX_PROPERTIES_BYTES = 1 << 20  # a deck's properties are a few hundred bytes; more is not read
_XML = {"dc": "http://purl.org/dc/elements/1.1/", "dcterms": "http://purl.org/dc/terms/"}

BEHIND_A_FOLDER = "its folder cannot be opened"  # a file seen earlier inside a folder that can no longer be opened
ALL_STATES = ("active", "removed", "empty", "unreadable", "binned", "compressed")
# A quick scan reads again every file saved this long before the last scan began, or later: a shared drive's clock
# can differ from this laptop's, and FAT keeps times only to 2 seconds.
CLOCK_MARGIN = timedelta(hours=1)

_Found = tuple[Path, FileRow | None, dict[str, Any]]  # a file, what the last scan recorded there, what is recorded now


def revision_from_name(name: str) -> str | None:
    """The revision a file's name gives, such as B for "Roadmap rev B.pdf", or None. The extension is left out."""
    match = _REVISION.search(Path(name).stem)
    return next(group for group in match.groups() if group).upper() if match else None


def revision_from_fields(fields: tuple[str, ...]) -> str | None:
    """The revision written alongside an Ericsson document number in a document's own properties or slide footers,
    such as '6/221 09-ABC 100 0001 Uen Rev B' or '6/221 09-ABC 100 0001 Uen | A | 2026-01-20'."""
    for raw in fields:
        cleaned = _OOXML_ESCAPE.sub(" ", raw or "")
        if not _DOC_NUMBER.search(cleaned):
            continue
        if match := _REVISION.search(cleaned):
            return next(group for group in match.groups() if group).upper()
        if match := _FOOTER_REVISION.search(cleaned):
            return match.group(1).upper()
    return None


def resolve_doc_date(meta_date: datetime | None, name: str, mtime: datetime | None) -> tuple[datetime | None, str]:
    """A document's own date and where it came from: the date inside the file ("metadata"), else a date written
    YYYY-MM-DD in its name ("filename"), else its modified time ("file_mtime"), which a copy or a sync can change.
    Without any of them, (None, "unknown")."""
    if meta_date is not None:
        return meta_date, "metadata"
    for match in _NAME_DATE.finditer(Path(name).stem):
        try:
            return datetime(*map(int, match.groups()), tzinfo=UTC), "filename"
        except ValueError:  # such as 2026-13-40
            continue
    return (mtime, "file_mtime") if mtime is not None else (None, "unknown")


def doc_number_from_name_or_meta(name: str, subject: str | None = None) -> str | None:
    """The document number a file's name or a property field gives, written the usual way, or None.

    Ericsson's decimal form counts anywhere in the name or the field, such as "1_155 19-FGC 101 0490 Rev B.pdf"
    ("1/155 19-FGC 101 0490"); the language suffix ("Uen") is left out, and a sub-document's number keeps its own
    ending, such as "1/1551-CSA 113 7720-01". A short code such as "ERS-4490" counts only when it is the whole field,
    never in a name, where it is more often a product's name.
    """
    texts = (Path(name).stem, _OOXML_ESCAPE.sub(" ", subject)) if subject else (Path(name).stem,)
    for text in texts:
        match = _DOC_NUMBER.search(text)
        if match:
            prefix, decimal, letters, first, second, part = match.groups()
            return (f"{prefix + '/' if prefix else ''}{decimal.replace('_', ' ')}-{letters} {first}"
                    f"{' ' + second if second else ''}{'-' + part if part else ''}")
    code = (subject or "").strip()
    return code if _CODE.fullmatch(code) else None


def document_details(path: Path, kind: str) -> dict[str, Any]:
    """What a scan would record of a file added in the app: its revision, document number, own date and where that
    date came from. A file whose properties cannot be read gets the date its name or its modified time gives."""
    details = {"modified_at": _utc(path.stat().st_mtime)}
    try:
        inside = _inside_of(path, kind)
    except OSError:
        inside = _Inside()
    return {"revision": revision_from_name(path.name)} | _dated(path, inside, details)


def scan_place(catalogue: Catalogue, root: Path, *, name: str, kind: PlaceKind | None = None,
               quick: bool = False) -> ScanReport:
    """Record every file in the folder and its subfolders as the place `name`, in one transaction.

    A new place takes the kind given, or "folder"; a known place keeps its kind unless one is given. A known place is
    scanned at its folder as first written, even when the folder is given in other letter case or through a firmlink.
    Files gone since the last scan become removed. Names starting with "." and symbolic links are left out, and links
    are never followed. A subfolder that cannot be opened is listed in the report, not stored, and the files seen in
    it earlier stay, unreadable. A folder that cannot be opened at all raises its OSError and changes nothing; a
    missing one raises NotADirectoryError. A place the catalogue refuses raises a PlaceRefused (see
    Inventory.ensure_place), and so does a scan asked for while another one runs, in this process or another
    (ScanRunningError): it never waits.

    A quick scan, as the app's timed and drive-full scans are, compares two times only: when the last scan of the
    place began, and when each file was last edited or saved. A file the last scan recorded and not edited or saved
    since (less CLOCK_MARGIN) is taken as recorded: it is not read, and its row is not written again. A file's last
    edit or save is the later of its modified time, which a copy or a restore can set back, and its status-change
    time, which every write moves forward and nothing sets back. A scan by hand looks at every file.
    """
    root = Path(root)
    if not root.is_dir():
        raise NotADirectoryError(f"no such folder: {root}")
    root = root.resolve()
    inventory = Inventory(catalogue)
    files: list[_Found] = []
    unopened: list[tuple[Path, str]] = []
    unchanged = 0
    with catalogue.transaction():
        inventory.take_scan_lock()  # first, so a second scan is refused before it waits on anything
        place_id = inventory.ensure_place(name, kind, root)
        root = inventory.root_of(place_id)  # the same folder, as first written, so each file keeps its path
        last_scan = inventory.scanned_at(place_id) if quick else None  # None: every file is looked at
        recorded = {row.path: row for row in inventory.files_under(place_id, root, ALL_STATES)}  # one query
        own_flags = compressed.flag_paths_under(catalogue, root)
        walked: set[Path] = set()
        for path, st in _walk(root, unopened):
            if path in own_flags:  # a flag file precise compression wrote: ffdrive's own
                continue
            if path.name.endswith(FLAG_SUFFIX) and _is_flag_file(path):
                continue  # a flag file whose record is gone: it still rebuilds its file, and is no file of the place
            walked.add(path)
            known = recorded.get(path)
            if known is not None and known.state == "compressed":  # the original, or a file of its name, is back
                _original_back(catalogue, known)
            if last_scan is not None and _saved_before(known, st, last_scan - CLOCK_MARGIN):
                files.append((path, known, _as_recorded(known)))
                unchanged += 1
                continue
            details = _look_at(path, st, known, inventory)
            inventory.record_file(place_id, path, **details)
            files.append((path, known, details))
        behind = set()
        for folder, _ in unopened:  # what was seen in it is probably still there: unreadable, not removed
            for row in inventory.files_under(place_id, folder, PRESENT_STATES):
                behind.add(row.path)
                if row.state == "compressed":  # its flag file cannot be seen, so it stays as it is, never dropped
                    files.append((row.path, row, _as_recorded(row)))
                    continue
                details = _as_recorded(row) | {"state": "unreadable", "note": BEHIND_A_FOLDER}
                inventory.record_file(place_id, row.path, **details)
                files.append((row.path, row, details))
        for row in recorded.values():  # a compressed file is still there while its flag file is
            if row.state == "compressed" and row.path not in walked and row.path not in behind:
                kept = compressed.compressed(catalogue, row.id)
                if kept is not None and kept.flag_path.is_file():
                    files.append((row.path, row, _as_recorded(row)))
                elif kept is not None:
                    compressed.remove_compressed(catalogue, row.id)  # its flag file went: the file is removed
        from ffdrive.cleanup.precise import check_place  # here: clean-up uses this module

        check_place(catalogue, place_id, thorough=not quick)  # a scan by hand reads every chunk again
        seen = {path for path, _, _ in files}
        gone = {row[0] for row in catalogue.connection.execute(  # the contents whose copy here is about to go
            "SELECT content_id FROM files WHERE place_id = %s AND state NOT IN ('removed', 'binned') "
            "AND content_id IS NOT NULL "
            "AND path <> ALL(%s::text[])", (place_id, [str(path) for path in seen]))}
        removed = inventory.mark_missing(place_id, seen)
        from ffdrive.search.outbox import queue_contents  # here: outbox's modules use this one
        from ffdrive.processing.versions import rebuild_version_links  # here: versions reads the names this module parses

        rebuild_version_links(catalogue)
        queue_contents(catalogue, gone | {c for _, known, details in files for c in _copy_changes(known, details)})
        from ffdrive.search.pieces import refresh_headers  # here: pieces uses the modules that use this one

        refresh_headers(catalogue, {c for _, known, details in files for c in _dating_changes(known, details)})
    return _report(place_id, name, files, unopened, removed, unchanged)


def _original_back(catalogue: Catalogue, row: FileRow) -> None:
    """A file is at a compressed file's path again. When it is the original, its flag file stands for nothing more:
    the flag file and its record go, and the chunks only it took are deleted at the next clean-up run. Any other file
    is a new one: the flag file stays, rebuilding the earlier file, and still keeps its chunks."""
    kept = compressed.compressed(catalogue, row.id)
    if kept is None:
        return
    try:
        same_as_original = kept.flag_path.is_file() and sha256_of(row.path) == kept.sha256
    except OSError:
        same_as_original = False
    if same_as_original:
        kept.flag_path.unlink(missing_ok=True)
    compressed.remove_compressed(catalogue, row.id)


def _is_flag_file(path: Path) -> bool:
    """Whether a file named like a flag file is one ffdrive wrote."""
    try:
        read_manifest(path)
    except (OSError, RebuildError, zipfile.BadZipFile, KeyError, ValueError):
        return False
    return True


def _saved_before(known: FileRow | None, st: os.stat_result, moment: datetime) -> bool:
    """Whether a file the last scan recorded was last edited or saved before `moment`, with its size and modified time
    as recorded. A file new to the place, seen removed, binned, compressed, behind a folder that could not be opened,
    that could not be read, or that must be dated again is always looked at."""
    if (known is None or known.state in ("removed", "binned", "unreadable", "compressed")
            or known.note == BEHIND_A_FOLDER or known.date_source == "unknown"):
        return False
    if (known.size_bytes, known.modified_at) != (st.st_size, _utc(st.st_mtime)):
        return False
    return _utc(max(st.st_mtime, st.st_ctime)) < moment


def _dating_changes(known: FileRow | None, details: dict) -> set[int]:
    """The content whose pieces' headers name this file's document number, revision or date, when one changed."""
    before = (known.doc_number, known.revision, known.doc_date, known.date_source) if known is not None else None
    after = (details.get("doc_number"), details.get("revision"), details.get("doc_date"), details.get("date_source"))
    return {details["content_id"]} if before is not None and before != after and details.get("content_id") else set()


def _copy_changes(known: FileRow | None, details: dict) -> set[int]:
    """The contents whose copy here appeared, changed content or changed state: who may open them may change."""
    now = (details.get("content_id"), details.get("state"))
    before = (known.content_id, known.state) if known is not None else (None, None)
    return {c for c in (now[0], before[0]) if c is not None} if now != before else set()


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
        subfolders[:] = sorted(sub for sub in subfolders if not sub.startswith(".")
                               and not _placed_by_cleanup(Path(folder) / sub))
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
        if name.startswith(".") or name.endswith(POINTER_SUFFIX):  # a pointer clean-up left is ffdrive's, not the place's
            continue
        try:
            entries.append((folder / name, (folder / name).lstat()))
        except FileNotFoundError:  # gone since the folder was listed
            continue
    return entries


def _placed_by_cleanup(folder: Path) -> bool:
    """Whether a folder is a smaller version clean-up put in a recording's place: ffdrive's own data, which is never
    scanned as files of the place, so none of them is ever proposed for clean-up itself."""
    return folder.name.endswith(PACKAGE_SUFFIX) and (folder / "manifest.json").is_file()


@dataclass(frozen=True)
class _Inside:
    """What a document says about itself in its properties, or why it cannot be opened."""

    author: str | None = None
    title: str | None = None
    fields: tuple[str, ...] = ()  # property fields that may hold its document number, such as the subject
    date: datetime | None = None  # its own date: when last changed, else when made
    problem: str | None = None


def _look_at(path: Path, st: os.stat_result, known: FileRow | None, inventory: Inventory) -> dict[str, Any]:
    """What to record about a file: its details, and its content unless it is empty or cannot be read."""
    details = _common_details(st) | {"revision": revision_from_name(path.name)}
    if st.st_size == 0:
        return details | _dated(path, _Inside(), details) | {"state": "empty"}
    kind = content_kind(path)
    if (known is not None and known.state != "removed" and known.note != BEHIND_A_FOLDER
            and known.content_id is not None
            and (known.size_bytes, known.modified_at) == (st.st_size, details["modified_at"])):
        kept = {"state": known.state, "note": known.note, "content_id": known.content_id, "author": known.author,
                "title": known.title}  # unchanged since the last scan: not hashed again
        if known.content_method not in CURRENT_METHODS:  # no content fingerprint yet, or one made an older way
            inventory.set_content_fingerprint(known.content_id, content_fingerprint(path, known.sha256))
        if (known.media_info or {}).get("v") != MEDIA_INFO_VERSION:  # its media details not read yet, or read before
            inventory.set_media_info(known.content_id, inspect_media(path, kind))
        if known.date_source != "unknown":
            return details | kept | {"doc_number": known.doc_number, "doc_date": known.doc_date,
                                     "date_source": known.date_source}
        try:  # scanned before dates were kept: read only its properties now
            inside = _inside_of(path, kind)
        except OSError:
            inside = _Inside()
        return details | kept | _dated(path, inside, details)
    try:
        sha256 = sha256_of(path)
        inside = _inside_of(path, kind)
    except OSError as error:
        return details | _dated(path, _Inside(), details) | {"state": "unreadable",
                                                            "note": error.strerror or str(error)}
    content_id = inventory.upsert_content(sha256, kind, st.st_size)
    if inventory.content_method(content_id) not in CURRENT_METHODS:  # the same bytes found before are not read again
        inventory.set_content_fingerprint(content_id, content_fingerprint(path, sha256))
    if (inventory.media_info(content_id) or {}).get("v") != MEDIA_INFO_VERSION:
        inventory.set_media_info(content_id, inspect_media(path, kind))
    return details | _dated(path, inside, details) | {
        "state": "unreadable" if inside.problem else "active", "note": inside.problem, "author": inside.author,
        "title": inside.title, "content_id": content_id}


def _dated(path: Path, inside: _Inside, details: dict[str, Any]) -> dict[str, Any]:
    """A file's document number, revision (from its name first, else its Ericsson footer/properties), own date and
    where that date came from."""
    numbers = (doc_number_from_name_or_meta(path.name, field) for field in (*inside.fields, None))
    doc_date, date_source = resolve_doc_date(inside.date, path.name, details["modified_at"])
    number = next((n for n in numbers if n), None)
    preliminary = _PRELIMINARY.search(Path(path.name).stem) if number else None  # "…_PA1.pdf", with a number
    rev = (details.get("revision") or revision_from_name(path.name) or (preliminary[1] if preliminary else None)
           or revision_from_fields(inside.fields))
    return {"revision": rev, "doc_number": number, "doc_date": doc_date, "date_source": date_source}


def _common_details(st: os.stat_result) -> dict[str, Any]:
    """The size, owner and dates (in UTC) of a file or folder."""
    return {"size_bytes": st.st_size, "owner": _owner(st.st_uid),
            "created_at": _utc(getattr(st, "st_birthtime", st.st_ctime)), "modified_at": _utc(st.st_mtime)}


def _as_recorded(row: FileRow) -> dict[str, Any]:
    """A file's details as they were last recorded."""
    return {"size_bytes": row.size_bytes, "created_at": row.created_at, "modified_at": row.modified_at,
            "owner": row.owner, "state": row.state, "note": row.note, "content_id": row.content_id,
            "author": row.author, "title": row.title, "revision": row.revision, "doc_number": row.doc_number,
            "doc_date": row.doc_date, "date_source": row.date_source}


def _inside_of(path: Path, kind: str) -> _Inside:
    if kind == "pdf":
        return _read_pdf(path)
    if kind == "pptx":
        return _read_pptx(path)
    if path.suffix.lower() == ".msg":
        return _read_msg(path)
    return _Inside()


def _read_msg(path: Path) -> _Inside:
    """An Outlook .msg file's sender, subject and MAPI date, or why it cannot be opened."""
    try:
        msg = read_msg(path)
    except ValueError as error:
        return _Inside(problem=str(error))
    subject = _text(msg.subject)
    return _Inside(
        author=_text(msg.sender),
        title=subject,
        fields=(subject,) if subject else (),
        date=msg.date,
    )


def _read_pdf(path: Path) -> _Inside:
    """A PDF's author, title, subject, footer document number and own date, or why it cannot be opened."""
    try:
        doc = pymupdf.open(path)
    except pymupdf.FileDataError:
        return _Inside(problem="not a PDF, or damaged")
    with doc:
        if doc.needs_pass:
            return _Inside(problem="password-protected")
        metadata = doc.metadata or {}
        subject = _text(metadata.get("subject"))
        keywords = _text(metadata.get("keywords"))
        fields: list[str] = [v for v in (subject, keywords) if v]
        if not any(_DOC_NUMBER.search(f) for f in fields):
            for page_idx in range(min(3, doc.page_count)):
                page_txt = _text(doc[page_idx].get_text())
                if page_txt and _DOC_NUMBER.search(page_txt):
                    fields.append(page_txt)
                    break
        return _Inside(author=_text(metadata.get("author")), title=_text(metadata.get("title")),
                       fields=tuple(fields),
                       date=pdf_date(metadata.get("modDate")) or pdf_date(metadata.get("creationDate")))


def _read_pptx(path: Path) -> _Inside:
    """A PowerPoint deck's author, title, subject, description, identifier, slide footer doc number and own date from
    its properties, or why it cannot be opened."""
    with path.open("rb") as file:
        if file.read(len(OLD_OFFICE)) == OLD_OFFICE:
            return _Inside(problem=LOCKED_OR_OLD_DECK)
    slide_fields: list[str] = []
    try:
        with zipfile.ZipFile(path) as deck:
            names = set(deck.namelist())
            if "ppt/presentation.xml" not in names:
                return _Inside(problem=NOT_A_DECK)
            root = None
            if (_PPTX_PROPERTIES in names
                    and deck.getinfo(_PPTX_PROPERTIES).file_size <= _MAX_PROPERTIES_BYTES):
                root = ElementTree.fromstring(deck.read(_PPTX_PROPERTIES))
            slide_xmls = sorted(
                (n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml")),
                key=lambda s: int(digits) if (digits := s.removeprefix("ppt/slides/slide").removesuffix(".xml")).isdigit() else 9999,
            )
            for slide_name in slide_xmls[:5]:
                if deck.getinfo(slide_name).file_size <= _MAX_PROPERTIES_BYTES:
                    s_root = ElementTree.fromstring(deck.read(slide_name))
                    joined = _text(" | ".join(t.strip() for t in s_root.itertext() if t and t.strip()))
                    if joined and _DOC_NUMBER.search(joined):
                        slide_fields.append(joined)
                        break
    except (zipfile.BadZipFile, ElementTree.ParseError, RuntimeError, ValueError, EOFError):
        return _Inside(problem=NOT_A_DECK)  # RuntimeError: an encrypted member; EOFError: a cut-off file

    if root is None:
        return _Inside(fields=tuple(slide_fields))

    def field(name: str) -> str | None:
        element = root.find(name, _XML)
        return _text(_OOXML_ESCAPE.sub(" ", element.text)) if element is not None and element.text else None

    fields = tuple(
        value for value in (field("dc:subject"), field("dc:identifier"), field("dc:description"), *slide_fields)
        if value
    )
    return _Inside(author=field("dc:creator"), title=field("dc:title"), fields=fields,
                   date=_w3c_date(field("dcterms:modified")) or _w3c_date(field("dcterms:created")))


def _w3c_date(raw: str | None) -> datetime | None:
    """A date as Office writes it in a deck's properties, such as "2026-02-01T09:30:00Z", in UTC; None if not one."""
    try:
        moment = datetime.fromisoformat(raw) if raw else None
    except ValueError:
        return None
    if moment is None:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _text(value: str | None) -> str | None:
    """A detail as text the database can store, or None when it is blank. NUL characters are dropped, and each
    character that cannot be written as UTF-8, such as half of a broken character pair, becomes "?"."""
    text = (value or "").replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    return text.strip() or None


def _owner(uid: int) -> str | None:
    """The name of the user with this id, or the id itself when this computer does not know it; None on Windows, which
    gives files no user id."""
    if pwd is None:
        return None
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def _utc(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def _report(place_id: int, name: str, files: list[_Found], unopened: list[tuple[Path, str]],
            removed: int, unchanged: int) -> ScanReport:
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
                      unopened_folders=unopened, unchanged=unchanged)
