"""Step 3, pass 2: drop blank screens, remove black borders, and spot a speaker with no slide."""

from __future__ import annotations

from collections.abc import Callable

from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from ffdrive.faces import haar_faces
from ffdrive.core.models import ScreenKind
from ffdrive.processing.words import words_of

# A blank screen has at least this share of pixels within BLANK_TOLERANCE of its median. A title slide
# with two short lines differs in about 1% of its pixels, a one-word title in 0.4%, while a black screen
# with "Connecting..." or a mouse pointer differs in 0.03%. Dropping a real slide loses information;
# keeping a loading screen costs one small picture.
BLANK_SHARE = 0.999
BLANK_TOLERANCE = 16  # ...within this many grey levels of its median
BORDER_DARK = 16  # an edge row or column whose brightest pixel is at most this is a black border
BORDER_MIN_AREA = 0.25  # keep a crop only if at least this share of the picture remains
SPEAKER_FACE_SHARE = 0.12  # speaker only: faces cover at least this share of the picture...
SPEAKER_MAX_WORDS = 5  # ...and there are at most this many words on it
THUMBNAIL_WIDTH = 320


def is_blank(image_bgr: np.ndarray) -> bool:
    """A black or white screen, or a loading picture with only a little text on it."""
    grey = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    near_median = np.abs(grey.astype(np.int16) - int(np.median(grey))) <= BLANK_TOLERANCE
    return near_median.mean() >= BLANK_SHARE


def remove_black_borders(image_bgr: np.ndarray) -> np.ndarray:
    """The picture without black bars around it, unless too little would remain."""
    grey = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    rows = np.flatnonzero(grey.max(axis=1) > BORDER_DARK)
    cols = np.flatnonzero(grey.max(axis=0) > BORDER_DARK)
    if rows.size == 0 or cols.size == 0:
        return image_bgr
    y0, y1, x0, x1 = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
    if (y1 - y0) * (x1 - x0) < BORDER_MIN_AREA * grey.size:
        return image_bgr
    return image_bgr[y0:y1, x0:x1]


def classify(image_bgr: np.ndarray, *, face_boxes=haar_faces,
             ocr: Callable[[np.ndarray], str] | None = None) -> tuple[ScreenKind, np.ndarray]:
    """What a picture shows, and the picture without borders (the original picture when blank). `ocr` reads its
    words; without one, the configured OCR engine does."""
    from ffdrive.engines import configured  # here: until the video engine is given its OCR engine

    ocr = ocr or configured().ocr.read
    if is_blank(image_bgr):  # on the whole picture, before any border is removed
        return ScreenKind.BLANK, image_bgr
    clean = remove_black_borders(image_bgr)
    face_area = sum(w * h for _, _, w, h in face_boxes(clean))
    if face_area >= SPEAKER_FACE_SHARE * clean.shape[0] * clean.shape[1]:
        if len(words_of(ocr(clean))) <= SPEAKER_MAX_WORDS:
            return ScreenKind.SPEAKER_ONLY, clean
    return ScreenKind.SLIDE, clean


def save_thumbnail(image_bgr: np.ndarray, path: Path, width: int = THUMBNAIL_WIDTH) -> Path:
    """A small WebP of the picture, keeping its proportions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    h, w = image_bgr.shape[:2]
    small = cv2.resize(image_bgr, (width, max(1, round(h * width / w))), interpolation=cv2.INTER_AREA)
    Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB)).save(path, format="WEBP", quality=80)
    return path
