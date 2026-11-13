"""What clean-up measures: level C's sizes, a picture's size, and the pictures inside a PDF."""

from __future__ import annotations

from pathlib import Path

import pymupdf
from PIL import Image

STEPS = (1440, 1080, 720, 480, 360)  # level C's sizes: a video's height, a picture's shorter side; 360 is the least


def step_below(size: int) -> int | None:
    """The first of level C's sizes below this one; None when it is 360 or less already."""
    return next((step for step in STEPS if step < size), None)


def picture_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as image:
        return image.size


def pdf_pictures(path: Path) -> list[tuple[int, int, int, int]]:
    """Every picture in a PDF: its xref, width and height in pixels, and stored bytes; each picture only once."""
    found: dict[int, tuple[int, int, int, int]] = {}
    with pymupdf.open(path) as doc:
        for page in doc:
            for xref, _smask, width, height, *_ in page.get_images(full=True):
                if xref not in found:
                    found[xref] = (xref, width, height, len(doc.xref_stream_raw(xref)))
    return list(found.values())
