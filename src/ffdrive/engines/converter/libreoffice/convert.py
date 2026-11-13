"""Today's converter: LibreOffice, run headless with a profile of its own for each conversion, so a LibreOffice window
open on the laptop neither blocks it nor is changed by it.

LibreOffice fetches what a file links to while it draws it, and ffdrive never touches the network (N2.1), so it is given
a copy in which every such link points nowhere. The file itself is never changed.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import zipfile
import zlib
from pathlib import Path
from xml.etree import ElementTree
from xml.etree.ElementTree import ParseError

from ffdrive.engines.converter.interface import ConversionFailed

SOFFICE_NAMES = ("soffice", "libreoffice")  # LibreOffice's command, as Homebrew and Linux packages name it
SOFFICE_PLACES = ("/Applications/LibreOffice.app/Contents/MacOS/soffice",  # where its installers put it
                  r"C:\Program Files\LibreOffice\program\soffice.exe",
                  r"C:\Program Files (x86)\LibreOffice\program\soffice.exe")
CONVERT_TIMEOUT_S = 300  # a deck gets this long to be drawn: its slides can be drawn from their text instead
LIBREOFFICE_TIMEOUT_S = 600  # any other file gets this long to become a PDF; then it fails
# LibreOffice's import filter for each ending: without one, it converts a damaged file as if it were plain text
LIBREOFFICE_FILTERS = {".docx": "MS Word 2007 XML", ".odt": "writer8", ".xlsx": "Calc MS Excel 2007 XML",
                       ".odp": "impress8"}
CANNOT_OPEN = "LibreOffice cannot open it: it may be damaged or password-protected"
DAMAGED = "cannot be read, or damaged"
_HIDDEN_TOO = 'pdf:impress_pdf_Export:{"ExportHiddenSlides":{"type":"boolean","value":"true"}}'
_RELATIONSHIPS = "http://schemas.openxmlformats.org/package/2006/relationships"
NOWHERE = "ffdrive-offline-link-removed"  # a link's new target: a file that is not there, so nothing is fetched
OPC_TYPES = {".docx", ".xlsx"}  # parts with relationships, like a deck: their outside links are in the .rels parts
ODF_TYPES = {".odt", ".odp"}  # OpenDocument: their links are xlink:href attributes in the XML parts
_TAG = re.compile(rb"<(?:[A-Za-z_][\w.-]*:)?([A-Za-z_][\w.-]*)\s[^<>]*>")  # a start tag with attributes, and its name
_HREF = re.compile(rb"""(\s[A-Za-z_][\w.-]*:href\s*=\s*)(["'])(.*?)\2""", re.S)
_OUTSIDE = re.compile(rb"\s*(?:[A-Za-z][A-Za-z0-9+.-]*:|/|\\|\.\./)")  # a scheme or drive, a root, a share, a folder up
# Where an OpenDocument link goes instead: beside the file, where nothing is. A path not starting with ../ would name a
# part inside the file, and LibreOffice takes a file naming a part it lacks as damaged.
ODF_NOWHERE = f"../{NOWHERE}".encode()


class LibreOffice:
    def available(self) -> bool:
        return find_soffice() is not None

    def to_pdf(self, source: Path, folder: Path, *, hidden_slides: bool = False) -> Path:
        soffice = find_soffice()
        if soffice is None:
            raise ConversionFailed("LibreOffice is not installed")
        suffix = source.suffix.lower()
        deck = suffix == ".pptx"
        placed = _place_deck(source, folder) if deck else offline_input(source, folder)
        command = [soffice, f"-env:UserInstallation={(folder / 'profile').as_uri()}", "--headless", "--norestore",
                   "--nolockcheck"]
        if suffix in LIBREOFFICE_FILTERS:
            command.append(f"--infilter={LIBREOFFICE_FILTERS[suffix]}")
        command += ["--convert-to", _HIDDEN_TOO if hidden_slides else "pdf", "--outdir", str(folder / "out"),
                    str(placed)]
        timeout_s = CONVERT_TIMEOUT_S if deck else LIBREOFFICE_TIMEOUT_S
        try:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.PIPE, text=True, errors="replace",
                                       start_new_session=hasattr(os, "killpg"))
        except OSError as error:
            raise ConversionFailed(f"LibreOffice could not be started ({error.strerror or error})") from error
        try:
            _, errors = process.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _stop(process)
            raise ConversionFailed(f"LibreOffice took longer than {timeout_s // 60} minutes") from None
        if "source file could not be loaded" in errors:  # damaged, or password-protected
            raise ConversionFailed(CANNOT_OPEN)
        pdf = folder / "out" / f"{placed.stem}.pdf"
        if not (pdf.is_file() and pdf.stat().st_size):
            raise ConversionFailed("LibreOffice could not convert it")
        return pdf


def find_soffice() -> str | None:
    """LibreOffice's command: on the PATH, else where its installer puts it on macOS and Windows; None without it."""
    for candidate in (*SOFFICE_NAMES, *SOFFICE_PLACES):
        if found := shutil.which(candidate):
            return found
    return None


def _place_deck(deck: Path, folder: Path) -> Path:
    """The deck under a plain name in the folder, so the PDF LibreOffice writes has a known name, whatever the deck is
    called. A deck that links pictures, media or objects from outside gets a copy whose links point nowhere: some
    LibreOffice versions fetch them while drawing, and ffdrive never touches the network. Other decks get a link to
    them, or a copy where links cannot be made (Windows lets only administrators make them)."""
    placed = folder / "deck.pptx"
    if offline_copy(deck, placed):
        return placed
    try:
        placed.symlink_to(deck)
    except OSError:
        shutil.copyfile(deck, placed)
    return placed


def offline_copy(deck: Path, dest: Path) -> bool:
    """Write a copy of the deck, or of any Office file kept as parts with relationships (.docx, .xlsx), to `dest` in
    which every link to something outside it that could be loaded while it is drawn (a picture, a sound, a video, a
    linked object or chart data) points nowhere; hyperlinks, which are only followed when clicked, stay. False, and
    nothing written, when it links to nothing that could be loaded."""
    changed: dict[str, bytes] = {}
    with zipfile.ZipFile(deck) as source:
        for item in source.infolist():
            if not item.filename.endswith(".rels") or item.file_size > 1 << 20:
                continue
            xml = source.read(item)
            if b'TargetMode="External"' not in xml:
                continue
            root = ElementTree.fromstring(xml)
            loads = [r for r in root if r.get("TargetMode") == "External" and not r.get("Type", "").endswith("/hyperlink")]
            for relationship in loads:
                relationship.set("Target", NOWHERE)
            if loads:
                ElementTree.register_namespace("", _RELATIONSHIPS)
                changed[item.filename] = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
        if not changed:
            return False
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as copy:
            for item in source.infolist():
                copy.writestr(item, changed.get(item.filename) or source.read(item))
    return True


def _stop(process: subprocess.Popen) -> None:
    """Stop LibreOffice and the program it starts of its own: its whole process group on macOS and Linux, its process
    tree on Windows."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGKILL)
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
    except ProcessLookupError:  # it ended meanwhile
        pass
    process.wait()


def offline_input(path: Path, folder: Path) -> Path:
    """The file LibreOffice converts: a copy in `folder` in which every link to something outside the file that could
    be loaded while it is drawn points nowhere, or the file itself when it links to nothing such. LibreOffice fetches
    linked pictures while it draws, and ffdrive never touches the network (N2.1). The file itself is never changed."""
    suffix = path.suffix.lower()
    copy = folder / f"document{suffix}"  # a plain name: the PDF LibreOffice writes is named after it
    try:
        if suffix in OPC_TYPES and offline_copy(path, copy):
            return copy
        if suffix in ODF_TYPES and _offline_odf_copy(path, copy):
            return copy
    except zipfile.BadZipFile:  # not a zip at all, so it links to nothing: LibreOffice cannot open it, and says so
        return path
    except (zlib.error, ParseError) as error:  # its links cannot be read, so they cannot be cut: never converted
        raise ConversionFailed(DAMAGED) from error
    return path


def _offline_odf_copy(document: Path, dest: Path) -> bool:
    """Write a copy of an OpenDocument file to `dest` in which every link that could be loaded while it is drawn (a
    picture, an object, a section or a table from elsewhere) points nowhere. A link counts when it names a scheme or a
    drive, a root, a share or a folder above the file; the file's own parts are named from inside it. Hyperlinks (the
    elements named a), followed only when clicked, stay. Everything else is kept byte for byte. False, and nothing
    written, when it links to nothing that could be loaded."""
    def rewrite(tag: re.Match) -> bytes:
        if tag.group(1) == b"a":
            return tag.group(0)
        return _HREF.sub(lambda href: href.group(1) + href.group(2) + ODF_NOWHERE + href.group(2)
                         if _OUTSIDE.match(href.group(3)) else href.group(0), tag.group(0))

    changed: dict[str, bytes] = {}
    with zipfile.ZipFile(document) as source:
        for item in source.infolist():
            if not item.filename.endswith(".xml") or item.file_size > 64 << 20:
                continue
            xml = source.read(item)
            if b"href" in xml and (new := _TAG.sub(rewrite, xml)) != xml:
                changed[item.filename] = new
        if not changed:
            return False
        with zipfile.ZipFile(dest, "w") as copy:
            for item in source.infolist():  # mimetype first and stored, as OpenDocument wants: kept as it was
                copy.writestr(item, changed.get(item.filename) or source.read(item))
    return True
