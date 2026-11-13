"""Adding presentations (PDFs) to the catalogue, one slide per page.

A PDF slide is a pointer to its page: no picture is stored, because the PDF itself is kept.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pymupdf

from ffdrive.core.catalogue import Catalogue
from ffdrive.processing.fingerprint import phash_of
from ffdrive.storage.scan import document_details
from ffdrive.search.pieces import rebuild_pieces
from ffdrive.processing.versions import rebuild_version_links


class UnreadablePdfError(Exception):
    def __init__(self, path: Path, reason: str):
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


def add_pdf(catalogue: Catalogue, pdf_path: Path, render_width: int = 960,
            progress: Callable[[float], None] | None = None) -> list[int]:
    """Add every page of a PDF as a slide and return the slide ids in page order.

    A PDF whose content is already in the catalogue, under any name, adds nothing. A file that cannot be
    read, or stops partway, adds nothing either, and raises UnreadablePdfError or the error that stopped it.
    """
    pdf_path = Path(pdf_path).resolve()  # stored absolute, so the pointer works from any folder
    sha256 = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    existing = catalogue.find_source_by_sha256(sha256)
    if existing is not None:
        return catalogue.slides_of_source(existing)
    try:
        doc = pymupdf.open(pdf_path)
    except pymupdf.FileDataError as e:
        raise UnreadablePdfError(pdf_path, "not a PDF, or damaged") from e
    with doc:
        if doc.needs_pass:
            raise UnreadablePdfError(pdf_path, "password-protected")
        with catalogue.transaction():  # all pages, or none
            source_id = catalogue.add_source("pdf", pdf_path, pdf_path.stat().st_size, sha256,
                                             document_details(pdf_path, "pdf"))
            ids = []
            for number, page in enumerate(doc, start=1):
                ids.append(catalogue.add_slide(source_id, phash_of(render_page(page, render_width)), page.get_text(),
                                               page_number=number))
                if progress is not None:
                    progress(number / doc.page_count)
            rebuild_version_links(catalogue)  # its name may make it a version of another document
            rebuild_pieces(catalogue, source_id)  # searchable by its words at once
            return ids


def render_page(page: pymupdf.Page, width: int) -> np.ndarray:
    """Render one page as a BGR picture `width` pixels wide."""
    zoom = width / page.rect.width
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    return np.ascontiguousarray(rgb[:, :, ::-1])
