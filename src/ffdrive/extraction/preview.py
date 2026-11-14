from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from ffdrive.core.kinds import content_kind
from ffdrive.core.models import FileRow
from ffdrive.core.catalogue import Catalogue
from ffdrive.extraction.rebuilt import rebuilt_file
from ffdrive.reconstruct.reconstruct import RebuildError

PREVIEW_PAGES = 3  # the first pages a preview draws
TEXT_CHARS = 1500  # of the opening text a preview shows
TEXT_PAGES = 20  # the most pages read for that text
_DRAWN = ("pdf", "pptx", "document", "image")  # the kinds a preview draws page by page
NO_CONVERTER = "the converter that draws decks is not installed: download it to open it."


class NotExtractable(Exception):
    """A file that cannot be previewed or handed out now. `reason` says why, for people."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Preview:
    pages: int | None  # how many pages or slides the file has; None for a kind that has none
    pictures: int  # how many of its first pages have a picture to show
    text: str  # its opening text, at most TEXT_CHARS characters
    note: str | None  # what the preview cannot show, and why


def extracted_file(catalogue: Catalogue, row: FileRow, data_dir: Path) -> Path:
    """The file to hand out for its preview and its download, as the last scan recorded it: the file itself, or for a
    file kept by precise compression, a copy rebuilt from its flag file and checked against the original, kept a
    while in data/work/rebuilt. Raises NotExtractable when the file is gone, changed since the last scan (what ffdrive
    knows of it, and shows in search, would no longer be what it is), or cannot be rebuilt."""
    if row.state == "removed":
        raise NotExtractable("it is no longer in its place")
    if row.state == "compressed":
        try:
            return rebuilt_file(catalogue, row.id, row.sha256, row.path.name, data_dir)
        except RebuildError as error:
            raise NotExtractable(f"it cannot be rebuilt from its flag file: {error}") from None
    if row.state == "unreadable" and row.content_id is None:  # its bytes could not be read at the last scan
        raise NotExtractable(f"ffdrive could not read it at the last scan ({row.note}): scan its place again")
    try:
        st = row.path.lstat()
    except FileNotFoundError:
        raise NotExtractable(f"it is no longer there: {row.path}") from None
    except OSError as error:
        raise NotExtractable(f"ffdrive cannot read it ({error}): scan its place again") from None
    if not stat.S_ISREG(st.st_mode):
        raise NotExtractable("it is no longer a regular file: scan its place again")
    if (st.st_size, datetime.fromtimestamp(st.st_mtime, UTC)) != (row.size_bytes, row.modified_at):
        raise NotExtractable("it changed since the last scan: scan its place again")
    return row.path


def preview_of(catalogue: Catalogue, row: FileRow, data_dir: Path) -> Preview:
    """What the Search page shows of a file: how many pages it has, pictures of its first PREVIEW_PAGES pages, and its
    opening text. A PDF, a document or a picture is drawn as it is on disk, a deck or an Office file through the
    converter, once for each content: the pictures go where the library keeps page pictures (data/pages), the rest
    into data/previews. A recording shows the words said in it once it is processed. Raises NotExtractable as
    extracted_file does."""
    if row.state == "empty":
        return Preview(None, 0, "", "The file is empty.")
    if row.state == "unreadable":
        return Preview(None, 0, "", f"ffdrive cannot read it: {row.note}.")
    kind = content_kind(row.path)
    if kind in _DRAWN:
        return _drawn(catalogue, row, data_dir)
    if kind == "recording":
        return _recording(catalogue, row, data_dir)
    extracted_file(catalogue, row, data_dir)
    return Preview(None, 0, "", "ffdrive cannot draw this kind of file: download it to open it.")


def preview_picture(catalogue: Catalogue, row: FileRow, page: int, data_dir: Path) -> Path:
    """The picture of one of a file's first pages, drawn for its preview. Raises NotExtractable when the file has no
    picture for that page."""
    preview = preview_of(catalogue, row, data_dir)
    if not 1 <= page <= preview.pictures:
        raise NotExtractable(f"its preview has no picture of page {page}")
    from ffdrive.processing.library import page_picture  # here: the processing modules are heavy

    return page_picture(data_dir, row.sha256, page)


def _drawn(catalogue: Catalogue, row: FileRow, data_dir: Path) -> Preview:
    """A file's preview: from data/previews when drawn before, else drawn now and kept there, as is a note on why it
    cannot be drawn, except that the converter is missing, which installing it mends. A file that changes while it
    is drawn gives no preview, and nothing is kept of it."""
    from ffdrive.processing.library import page_picture  # here: the processing modules are heavy

    cache = data_dir / "previews" / f"{row.sha256}.json"
    if cache.is_file():
        kept = Preview(**json.loads(cache.read_text(encoding="utf-8")))
        if all(page_picture(data_dir, row.sha256, n).is_file() for n in range(1, kept.pictures + 1)):
            extracted_file(catalogue, row, data_dir)
            return kept
    path = extracted_file(catalogue, row, data_dir)
    stamp = _stamp(path)
    preview = _draw(path, row.sha256, data_dir)
    if _stamp(path) != stamp:  # changed while drawn: the pictures may show its new content under its old SHA-256
        for number in range(1, preview.pictures + 1):
            page_picture(data_dir, row.sha256, number).unlink(missing_ok=True)
        raise NotExtractable("it changed while its preview was drawn: scan its place again")
    if preview.note != NO_CONVERTER:
        _write(cache, json.dumps(asdict(preview)).encode("utf-8"))
        _prune(catalogue, data_dir)
    return preview


def _stamp(path: Path) -> tuple[int, int]:
    st = path.stat()
    return st.st_size, st.st_mtime_ns


def _write(path: Path, data: bytes) -> None:
    """Write a file whole or not at all: a request reading it meanwhile never finds half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_name(f".{path.name}.{os.getpid()}.new")
    staged.write_bytes(data)
    os.replace(staged, path)


def _prune(catalogue: Catalogue, data_dir: Path) -> None:
    """Delete the previews of contents no file present holds and the library does not hold: an older content of a
    file changed since, or of a file gone. Their page pictures go too; the library keeps those of its own files."""
    from ffdrive.processing.library import page_picture

    kept = catalogue.kept_shas()
    for note in (data_dir / "previews").glob("*.json"):
        if note.stem not in kept:
            pictures = Preview(**json.loads(note.read_text(encoding="utf-8"))).pictures
            for number in range(1, pictures + 1):
                page_picture(data_dir, note.stem, number).unlink(missing_ok=True)
            note.unlink()


def _draw(path: Path, sha256: str, data_dir: Path) -> Preview:
    """Draw a file's first pages, each kept once for its content, and read its opening text from its first
    TEXT_PAGES pages at most: a scanned book with no words is not read through. A file that cannot be opened, or
    with a damaged page, gets a note instead."""
    import cv2
    import pymupdf

    from ffdrive.processing.documents import RENDER_WIDTH, UnreadableDocumentError
    from ffdrive.processing.library import page_picture
    from ffdrive.processing.pdfs import render_page

    try:
        doc = _open(path, data_dir)
    except (UnreadableDocumentError, pymupdf.FileDataError) as error:
        return Preview(None, 0, "", f"ffdrive cannot open it: {getattr(error, 'reason', None) or 'damaged'}.")
    except NotExtractable as error:
        return Preview(None, 0, "", f"{error.reason}.")
    with doc:
        if doc.needs_pass:
            return Preview(None, 0, "", "It is password-protected.")
        shown = min(PREVIEW_PAGES, doc.page_count)
        text = ""
        for number in range(1, min(doc.page_count, max(shown, TEXT_PAGES)) + 1):
            try:  # MuPDF decodes a page's pictures only when the page is read
                page = doc.load_page(number - 1)
                picture = page_picture(data_dir, sha256, number)
                if number <= shown and not picture.is_file():
                    _write(picture, cv2.imencode(".png", render_page(page, RENDER_WIDTH))[1].tobytes())
                if len(text) < TEXT_CHARS:
                    text = " ".join(f"{text} {page.get_text()}".split())
            except pymupdf.mupdf.FzErrorFormat:
                return Preview(doc.page_count, 0, "", f"ffdrive cannot draw it: page {number} is damaged.")
            if number >= shown and len(text) >= TEXT_CHARS:
                break
        return Preview(doc.page_count, shown, text[:TEXT_CHARS], None)


def _open(path: Path, data_dir: Path):
    """A file as its pages: a PDF as it is, a deck turned into a PDF by the converter, and every other file as the
    library opens it."""
    import pymupdf

    from ffdrive.engines import configured
    from ffdrive.engines.converter.interface import ConversionFailed
    from ffdrive.processing.documents import open_document

    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return pymupdf.open(path)
    if suffix != ".pptx":
        return open_document(path, data_dir=data_dir)
    converter = configured().converter
    if not converter.available():
        raise NotExtractable(NO_CONVERTER.removesuffix("."))
    work = data_dir / "work"
    work.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="preview-", dir=work))
    try:
        return pymupdf.open(stream=converter.to_pdf(path, folder).read_bytes(), filetype="pdf")
    except ConversionFailed as failed:
        raise NotExtractable(f"ffdrive cannot draw it: {failed.reason}") from None
    finally:
        shutil.rmtree(folder)


def _recording(catalogue: Catalogue, row: FileRow, data_dir: Path) -> Preview:
    extracted_file(catalogue, row, data_dir)
    if not catalogue.in_library([row.content_id]):
        return Preview(None, 0, "", "A recording: its slides and the words said show here once it is processed.")
    said = " ".join(" ".join(piece.spoken_text for piece in catalogue.pieces_of(row.content_id)).split())
    return Preview(None, 0, said[:TEXT_CHARS], "A recording: open it in the Library to read it with its slides.")
