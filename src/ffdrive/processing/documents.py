"""Adding documents and pictures to the catalogue, one slide per page, with the pictures embedded in them.

Text files, web pages, e-books and pictures are opened by PyMuPDF; Office and OpenDocument files are first turned
into a PDF by the converter engine. PDFs and PowerPoint decks have pipelines of their own (pdfs.py, decks.py).
"""

from __future__ import annotations

import hashlib
import io
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import pymupdf
from PIL import Image, UnidentifiedImageError

from ffdrive.core.catalogue import Catalogue
from ffdrive.engines import Engines, configured
from ffdrive.engines.converter.interface import ConversionFailed, OfficeConverter
from ffdrive.processing.fingerprint import phash_of
from ffdrive.core.kinds import IMAGE_TYPES, MAIL_TYPES, OFFICE_TYPES, kind_of
from ffdrive.core.msg import annotate_chat_timestamps, msg_to_html, read_msg
from ffdrive.processing.library import page_picture
from ffdrive.core.models import SourceRecord
from ffdrive.processing.package import PackageReport, build_document_package, find_package, read_report
from ffdrive.processing.pdfs import render_page
from ffdrive.search.pieces import rebuild_pieces
from ffdrive.core.probe import sha256_of
from ffdrive.storage.scan import document_details

RENDER_WIDTH = 960  # a page picture's width, for its fingerprint, the viewer, and matching a recording's frames
PICTURE_PAGES = IMAGE_TYPES | {".cbz"}  # each page is a picture: its text is read by OCR, with no figures taken
KINDS = ("document", "image")  # what this module adds; PDFs and decks have pipelines of their own

_DAMAGED = {"document": "cannot be read, or damaged", "image": "not a picture, or damaged"}



class UnreadableDocumentError(Exception):
    """A document or picture that cannot be opened: damaged, password-protected, or LibreOffice cannot convert it.
    `reason` says why, for people."""

    def __init__(self, path: Path, reason: str):
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


@dataclass(frozen=True)
class DocumentReport:
    content_id: int
    package: PackageReport
    pages: int


def process_document(path: Path, *, catalogue: Catalogue, data_dir: Path, out_dir: Path,
                     progress: Callable[[float], None] | None = None,
                     engines: Engines | None = None) -> DocumentReport:
    """Process a document or a picture: each page goes into the catalogue, then its package is written.

    The same content is processed once, whatever the file is called, and its package keeps the name it was first
    added under. `progress` gets the share of pages read. The engines given read and convert it, else those
    ffdrive.toml chooses.
    """
    path, data_dir, out_dir = Path(path).resolve(), Path(data_dir).resolve(), Path(out_dir).resolve()
    sha256 = sha256_of(path)
    source = catalogue.source(_add(catalogue, path, sha256, data_dir, progress, engines or configured()))
    built = find_package(out_dir, source.path, sha256)
    package = (read_report(built, source.size_bytes) if built is not None
               else build_document_package(catalogue, source.id, out_dir))
    catalogue.set_package(source.id, package.package_dir, package.after_bytes)
    return DocumentReport(source.id, package, len(catalogue.slides_of_source(source.id)))


def add_document(catalogue: Catalogue, path: Path, *, data_dir: Path,
                 progress: Callable[[float], None] | None = None, engines: Engines | None = None) -> list[int]:
    """Add a document or a picture to the catalogue page by page, and return the pages' slide ids in page order.

    A file whose content is in the catalogue already, under any name, adds nothing. Nor does a file that cannot be
    opened or fails partway: it raises UnreadableDocumentError, or the error that stopped it.
    """
    path = Path(path).resolve()  # stored absolute, so a pointer to one of its pages works from any folder
    return catalogue.slides_of_source(_add(catalogue, path, sha256_of(path), Path(data_dir).resolve(), progress,
                                           engines or configured()))


def _add(catalogue: Catalogue, path: Path, sha256: str, data_dir: Path,
         progress: Callable[[float], None] | None, engines: Engines) -> int:
    """Add every page of a file and return its content id; a content added before just returns its id."""
    known = catalogue.find_source_by_sha256(sha256)
    if known is not None:
        return known
    kind = kind_of(path)
    if kind not in KINDS:
        raise ValueError(f"{path.name} is not a document or picture")
    suffix = path.suffix.lower()
    with (open_document(path, data_dir=data_dir, converter=engines.converter) as doc,
          catalogue.transaction()):  # all pages, or none
        source_id = catalogue.add_source(kind, path, path.stat().st_size, sha256, document_details(path, kind))
        for number in range(1, doc.page_count + 1):
            page = _load_page(doc, number, path)
            picture = render_page(page, RENDER_WIDTH)
            text = engines.ocr.read(_at_own_size(page)) if suffix in PICTURE_PAGES else page.get_text()
            catalogue.add_slide(source_id, phash_of(picture), text, page_number=number)
            if suffix in (OFFICE_TYPES | MAIL_TYPES):  # so the viewer need not convert or render it again
                _save_png(picture, page_picture(data_dir, sha256, number))
            if kind == "document" and suffix not in PICTURE_PAGES:
                for block in _embedded_pictures(page):
                    catalogue.add_figure(source_id, number, _save_figure(block, data_dir / "figures"),
                                         block["width"], block["height"], tuple(block["bbox"]))
            if progress is not None:
                progress(number / doc.page_count)
        rebuild_pieces(catalogue, source_id)  # searchable by its words at once, dated by its name or its file's time
    return source_id


def open_document(path: Path, *, data_dir: Path, converter: OfficeConverter | None = None) -> pymupdf.Document:
    """Open a document or a picture as its pages.

    The converter (else the one ffdrive.toml chooses) first turns an Office or OpenDocument file into a PDF, in
    data_dir's working folder; PyMuPDF cannot read WebP, so Pillow first turns a WebP picture into PNG; PyMuPDF opens
    every other file itself. Raises UnreadableDocumentError when it cannot be opened or is password-protected.
    """
    suffix = path.suffix.lower()
    try:
        if suffix in OFFICE_TYPES:
            doc = pymupdf.open(stream=_converted_to_pdf(path, data_dir, converter or configured().converter),
                               filetype="pdf")
        elif suffix in MAIL_TYPES:
            doc = pymupdf.open(stream=_msg_as_pdf(path), filetype="pdf")
        elif suffix == ".webp":
            doc = pymupdf.open(stream=_webp_as_png(path), filetype="png")
        else:
            doc = pymupdf.open(path)
    except pymupdf.FileDataError as error:
        raise UnreadableDocumentError(path, _DAMAGED[kind_of(path)]) from error
    if doc.needs_pass:
        doc.close()
        raise UnreadableDocumentError(path, "password-protected")
    return doc


def _load_page(doc: pymupdf.Document, number: int, path: Path) -> pymupdf.Page:
    """Page `number`. MuPDF decodes a picture only when its page is read, so a damaged picture shows up here."""
    try:
        return doc.load_page(number - 1)
    except pymupdf.mupdf.FzErrorFormat as error:
        raise UnreadableDocumentError(path, _DAMAGED[kind_of(path)]) from error


def _converted_to_pdf(path: Path, data_dir: Path, converter: OfficeConverter) -> bytes:
    """The PDF the converter turns an Office or OpenDocument file into, made in a folder of its own in data_dir's
    working folder, removed whole afterwards."""
    work = data_dir / "work"
    work.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="convert-", dir=work))
    try:
        return converter.to_pdf(path, folder).read_bytes()
    except ConversionFailed as failed:
        raise UnreadableDocumentError(path, failed.reason) from failed
    finally:
        shutil.rmtree(folder)


def _webp_as_png(path: Path) -> bytes:
    """A WebP picture as a PNG, losslessly."""
    out = io.BytesIO()
    try:
        with Image.open(path) as image:
            image.save(out, format="PNG")
    except UnidentifiedImageError as error:
        raise UnreadableDocumentError(path, _DAMAGED["image"]) from error
    return out.getvalue()


def _msg_as_pdf(path: Path) -> bytes:
    """An Outlook .msg message or meeting chat rendered as clean multi-page A4 PDF bytes."""
    try:
        msg = read_msg(path)
    except ValueError as error:
        raise UnreadableDocumentError(path, _DAMAGED["document"]) from error
    annotated = annotate_chat_timestamps(msg.body, path.parent, msg.date)
    story = pymupdf.Story(html=msg_to_html(msg, annotated))
    out = io.BytesIO()
    writer = pymupdf.DocumentWriter(out)
    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (36, 36, -36, -36)
    more = True
    while more:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
    writer.close()
    return out.getvalue()


def _at_own_size(page: pymupdf.Page) -> np.ndarray:
    """A picture page drawn at the picture's own width in pixels, so OCR can read small text."""
    return render_page(page, max(info["width"] for info in page.get_image_info()))


def _embedded_pictures(page: pymupdf.Page) -> list[dict]:
    """The pictures embedded in a page, each with its bytes (image), its format (ext), its size in pixels and where it
    sits on the page (bbox)."""
    blocks = page.get_text("dict", flags=pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]
    return [block for block in blocks if block["type"] == 1]


def _save_figure(block: dict, folder: Path) -> Path:
    """Store an embedded picture in its own format, named by the SHA-256 of its bytes, so the same picture is stored
    once."""
    path = folder / f"{hashlib.sha256(block['image']).hexdigest()}.{block['ext']}"
    if not path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        path.write_bytes(block["image"])
    return path


def page_picture_of(source: SourceRecord, page_number: int, data_dir: Path,
                    converter: OfficeConverter | None = None) -> Path:
    """A page's picture, drawn the first time it is needed and kept in data/pages. An Office file is converted once
    and all its pages drawn."""
    cached = page_picture(data_dir, source.sha256, page_number)
    if cached.exists():
        return cached
    with open_document(source.path, data_dir=data_dir, converter=converter) as doc:
        multi = source.path.suffix.lower() in (OFFICE_TYPES | MAIL_TYPES)
        for number in range(1, doc.page_count + 1) if multi else [page_number]:
            _save_png(render_page(_load_page(doc, number, source.path), RENDER_WIDTH),
                      page_picture(data_dir, source.sha256, number))
    return cached


def _save_png(picture: np.ndarray, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(cv2.imencode(".png", picture)[1].tobytes())
