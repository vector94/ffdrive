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

from ffdrive.core.kinds import LOCKED_OR_OLD_DECK, NOT_A_DECK, OLD_OFFICE, content_kind
from ffdrive.core.models import PRESENT_STATES, FileRow, PlaceKind, ScanReport
from ffdrive.core.probe import sha256_of
from ffdrive.db.accesses import record_access
from ffdrive.db.catalogue import Catalogue
from ffdrive.db.inventory import Inventory, PlaceRefused
from ffdrive.db.rules import load_rules
from ffdrive.processing.package import SUFFIX as PACKAGE_SUFFIX
from ffdrive.storage.content import CURRENT_METHODS, content_fingerprint
from ffdrive.storage.large import MEDIA_INFO_VERSION, inspect_media
from ffdrive.storage.rules import apply_important_rules, matching_rule, skips_file, skips_folder

try:
    import pwd  # the computer's user names, on macOS and Linux
except ImportError:  # Windows has none to look a file's owner up in
    pwd = None

_REVISION = re.compile(
    r"(?<![a-z0-9])rev(?:ision)?\.?(?:[ ._-]+(\d{1,3}(?:\.\d{1,3})+|[a-z0-9]{1,3})|([a-z]|\d{1,3}))(?![a-z0-9])"
    r"|[ _-]v(\d+(?:\.\d+)?)(?![a-z0-9])|(?<![a-z0-9])(r\d+[a-z])(?![a-z0-9])",
    re.IGNORECASE)

# A document number in Ericsson's decimal form, such as "1/155 19-FGC 101 0490": in a file name "_" stands for "/" and
# for spaces. Written in full or not at all: a product name such as "RBS-6000" is no document number.
_DOC_NUMBER = re.compile(r"(?<![\d/])(?:(\d{1,4})[/_])?(\d{3}(?:[ _]?\d{1,2})?)-([A-Z]{3})[ _](\d{3})(?:[ _](\d{1,4}))?"
                         r"(?!\d)")
_CODE = re.compile(r"[A-Z]{2,5}-\d{3,6}")  # such as "ERS-4490": counts only as a whole property field
_NAME_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")  # 2026-01-20
_PDF_DATE = re.compile(r"(?:D:)?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?(?:(Z)|([+-])(\d{2})'?(\d{2})?)?")
_PPTX_PROPERTIES = "docProps/core.xml"
_MAX_PROPERTIES_BYTES = 1 << 20  # a deck's properties are a few hundred bytes; more is not read
_XML = {"dc": "http://purl.org/dc/elements/1.1/", "dcterms": "http://purl.org/dc/terms/"}

BEHIND_A_FOLDER = "its folder cannot be opened"  # a file seen earlier inside a folder that can no longer be opened
ALL_STATES = ("active", "removed", "empty", "unreadable")

_Found = tuple[Path, FileRow | None, dict[str, Any]]  # a file, what the last scan recorded there, what is recorded now


def revision_from_name(name: str) -> str | None:
    """The revision a file's name gives, such as B for "Roadmap rev B.pdf", or None. The extension is left out."""
    match = _REVISION.search(Path(name).stem)
    return next(group for group in match.groups() if group).upper() if match else None


def pdf_date(raw: str | None) -> datetime | None:
    """A date as a PDF writes it, such as "D:20260315110000+01'00'", in UTC; None when blank or not a real date. A date
    without its time zone is taken as UTC."""
    match = _PDF_DATE.match((raw or "").strip())
    if match is None:
        return None
    year, month, day, hour, minute, second, zulu, sign, tz_hours, tz_minutes = match.groups()
    try:
        moment = datetime(int(year), int(month or 1), int(day or 1), int(hour or 0), int(minute or 0),
                          int(second or 0), tzinfo=UTC)
    except ValueError:  # such as month 13
        return None
    if sign and not zulu:
        offset = timedelta(hours=int(tz_hours), minutes=int(tz_minutes or 0))
        moment -= offset if sign == "+" else -offset
    return moment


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
    ("1/155 19-FGC 101 0490"); the language suffix ("Uen") is left out. A short code such as "ERS-4490" counts only
    when it is the whole field, never in a name, where it is more often a product's name.
    """
    for text in (Path(name).stem, subject or ""):
        match = _DOC_NUMBER.search(text)
        if match:
            prefix, decimal, letters, first, second = match.groups()
            return (f"{prefix + '/' if prefix else ''}{decimal.replace('_', ' ')}-{letters} {first}"
                    f"{' ' + second if second else ''}")
    code = (subject or "").strip()
    return code if _CODE.fullmatch(code) else None


def document_details(path: Path, kind: str) -> dict[str, Any]:
    """What a scan would record of a file added in the app: its revision, document number, own date and where that
    date came from. A file whose properties cannot be read gets the date its name or its modified time gives."""
    details = {"modified_at": _utc(path.stat().st_mtime)}
    try:
        inside = _read_pdf(path) if kind == "pdf" else _read_pptx(path) if kind == "pptx" else _Inside()
    except OSError:
        inside = _Inside()
    return {"revision": revision_from_name(path.name)} | _dated(path, inside, details)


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
    skipped: list[Path] = []
    with catalogue.transaction():
        inventory.take_scan_lock()  # first, so a second scan is refused before it waits on anything
        rules = load_rules(catalogue)
        place_id = inventory.ensure_place(name, kind, root)
        root = inventory.root_of(place_id)  # the same folder, as first written, so each file keeps its path
        for path, st in _walk(root, unopened, rules.skip_rules, skipped):
            known = inventory.known_file(place_id, path)
            details = _look_at(path, st, known, inventory)
            _record_with_access(catalogue, inventory, place_id, path, known, details)
            files.append((path, known, details))
        for folder, _ in unopened:  # what was seen in it is probably still there: unreadable, not removed
            for row in inventory.files_under(place_id, folder, PRESENT_STATES):
                if matching_rule(rules.skip_rules, root, row.path):
                    continue
                details = _as_recorded(row) | {"state": "unreadable", "note": BEHIND_A_FOLDER}
                inventory.record_file(place_id, row.path, **details)
                files.append((row.path, row, details))
        dropped = inventory.drop_files([row.id for row in inventory.files_under(place_id, root, ALL_STATES)
                                        if matching_rule(rules.skip_rules, root, row.path)])
        seen = {path for path, _, _ in files}
        gone = inventory.missing_contents(place_id, seen) | dropped
        removed = inventory.mark_missing(place_id, seen)
        apply_important_rules(catalogue, rules.important_rules, place_id)
        from ffdrive.processing.versions import rebuild_version_links  # here: versions reads the names this module parses
        from ffdrive.search.outbox import queue_contents  # here: outbox's modules use this one

        rebuild_version_links(catalogue)
        queue_contents(catalogue, gone | {c for _, known, details in files for c in _copy_changes(known, details)})
    return _report(place_id, name, files, unopened, removed, len(skipped))


def record_uploaded_files(catalogue: Catalogue, place_id: int, paths: list[Path],
                          important_rules: tuple[str, ...]) -> list[int]:
    """Record files written into a scanned place inside an open scan transaction, apply important rules, rebuild
    version links, and queue search index updates."""
    inventory = Inventory(catalogue)
    recorded: list[tuple[int, FileRow | None, dict[str, Any]]] = []
    for path in paths:
        known = inventory.known_file(place_id, path)
        details = _look_at(path, path.lstat(), known, inventory)
        file_id = _record_with_access(catalogue, inventory, place_id, path, known, details)
        recorded.append((file_id, known, details))
    apply_important_rules(catalogue, important_rules, place_id)
    from ffdrive.processing.versions import rebuild_version_links
    from ffdrive.search.outbox import queue_contents

    rebuild_version_links(catalogue)
    queue_contents(catalogue, {c for _, known, details in recorded for c in _copy_changes(known, details)})
    return [file_id for file_id, _, _ in recorded]


def _record_with_access(catalogue: Catalogue, inventory: Inventory, place_id: int, path: Path, known: FileRow | None,
                        details: dict[str, Any]) -> int:
    accessed_at = _utc(path.lstat().st_atime)
    file_id = inventory.record_file(place_id, path, accessed_at=accessed_at, **details)
    if known is not None and known.accessed_at is not None and accessed_at > known.accessed_at:
        record_access(catalogue, file_id, accessed_at, "scan")
    return file_id


def forget_place(catalogue: Catalogue, name: str) -> int:
    """Remove a scanned place and its recorded files from the catalogue, rebuild version links, and return how many
    file rows went."""
    with catalogue.transaction():
        removed = Inventory(catalogue).forget_place(name)
        from ffdrive.processing.versions import rebuild_version_links

        rebuild_version_links(catalogue)
    return removed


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


def _walk(root: Path, unopened: list[tuple[Path, str]], skip_rules: tuple[str, ...] = (),
          skipped: list[Path] | None = None) -> Iterator[tuple[Path, os.stat_result]]:
    """Every regular file under the folder, with its details.

    Each subfolder that cannot be opened goes in `unopened` with the reason, and nothing in it is looked at. One whose
    names can be listed but whose entries cannot be looked at counts as one that cannot be opened. A subfolder gone
    since it was listed is skipped. When the folder itself cannot be opened, its OSError is raised.
    """
    if skipped is None:
        skipped = []
    errors: list[OSError] = []
    for folder, subfolders, names in os.walk(root, onerror=errors.append, followlinks=False):
        visible = sorted(sub for sub in subfolders if not sub.startswith(".")
                         and not _placed_by_cleanup(Path(folder) / sub))
        skipped.extend(Path(folder) / sub for sub in visible if skips_folder(skip_rules, sub))
        subfolders[:] = [sub for sub in visible if not skips_folder(skip_rules, sub)]
        try:
            entries = _entries(Path(folder), names)
        except OSError as error:
            if Path(folder) == root:  # name the folder, not the entry inside it that could not be looked at
                raise OSError(error.errno, error.strerror, folder) from error
            subfolders[:] = []
            unopened.append((Path(folder), error.strerror or str(error)))
            continue
        for path, st in entries:
            if not stat.S_ISREG(st.st_mode):  # not a symbolic link, pipe or device
                continue
            if skips_file(skip_rules, path.name):
                skipped.append(path)
                continue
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
            inside = _read_pdf(path) if kind == "pdf" else _read_pptx(path) if kind == "pptx" else _Inside()
        except OSError:
            inside = _Inside()
        return details | kept | _dated(path, inside, details)
    try:
        sha256 = sha256_of(path)
        inside = _read_pdf(path) if kind == "pdf" else _read_pptx(path) if kind == "pptx" else _Inside()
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
    """A file's document number, its own date and where that date came from."""
    numbers = (doc_number_from_name_or_meta(path.name, field) for field in (*inside.fields, None))
    doc_date, date_source = resolve_doc_date(inside.date, path.name, details["modified_at"])
    return {"doc_number": next((n for n in numbers if n), None), "doc_date": doc_date, "date_source": date_source}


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


def _read_pdf(path: Path) -> _Inside:
    """A PDF's author, title, subject and own date, or why it cannot be opened."""
    try:
        doc = pymupdf.open(path)
    except pymupdf.FileDataError:
        return _Inside(problem="not a PDF, or damaged")
    with doc:
        if doc.needs_pass:
            return _Inside(problem="password-protected")
        metadata = doc.metadata or {}
        subject = _text(metadata.get("subject"))
        return _Inside(author=_text(metadata.get("author")), title=_text(metadata.get("title")),
                       fields=(subject,) if subject else (),
                       date=pdf_date(metadata.get("modDate")) or pdf_date(metadata.get("creationDate")))


def _read_pptx(path: Path) -> _Inside:
    """A PowerPoint deck's author, title, subject, identifier and own date from its properties, or why it cannot be
    opened. Only the small properties part is read, never the slides."""
    with path.open("rb") as file:
        if file.read(len(OLD_OFFICE)) == OLD_OFFICE:
            return _Inside(problem=LOCKED_OR_OLD_DECK)
    try:
        with zipfile.ZipFile(path) as deck:
            names = set(deck.namelist())
            if "ppt/presentation.xml" not in names:
                return _Inside(problem=NOT_A_DECK)
            if (_PPTX_PROPERTIES not in names
                    or deck.getinfo(_PPTX_PROPERTIES).file_size > _MAX_PROPERTIES_BYTES):
                return _Inside()
            root = ElementTree.fromstring(deck.read(_PPTX_PROPERTIES))
    except (zipfile.BadZipFile, ElementTree.ParseError, RuntimeError, ValueError, EOFError):
        return _Inside(problem=NOT_A_DECK)  # RuntimeError: an encrypted member; EOFError: a cut-off file

    def field(name: str) -> str | None:
        element = root.find(name, _XML)
        return _text(element.text) if element is not None else None

    fields = tuple(value for value in (field("dc:subject"), field("dc:identifier")) if value)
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
            removed: int, skipped: int) -> ScanReport:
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
                      unopened_folders=unopened, skipped=skipped)
