"""Adding presentations (PDFs) to the catalogue, one slide per page.

A PDF slide is a pointer to its page: no picture is stored, because the PDF itself is kept.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pymupdf

from slimstore.catalogue import Catalogue
from slimstore.fingerprint import phash_of


def add_pdf(catalogue: Catalogue, pdf_path: Path, render_width: int = 960) -> list[int]:
    """Add every page of a PDF as a slide and return the slide ids in page order.

    A PDF whose content is already in the catalogue, under any name, adds nothing.
    """
    pdf_path = Path(pdf_path)
    sha256 = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    existing = catalogue.find_source_by_sha256(sha256)
    if existing is not None:
        return catalogue.slides_of_source(existing)

    ids = []
    with pymupdf.open(pdf_path) as doc:  # a file that is not a PDF fails here, before anything is added
        source_id = catalogue.add_source("pdf", pdf_path, pdf_path.stat().st_size, sha256)
        for number, page in enumerate(doc, start=1):
            image = render_page(page, render_width)
            ids.append(catalogue.add_slide(source_id, phash_of(image), page.get_text(), page_number=number))
    return ids


def render_page(page: pymupdf.Page, width: int) -> np.ndarray:
    """Render one page as a BGR picture `width` pixels wide."""
    zoom = width / page.rect.width
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    return np.ascontiguousarray(rgb[:, :, ::-1])
