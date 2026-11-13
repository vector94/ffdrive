"""Step 3, pass 3: join build steps, then look for the same slide in the catalogue."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from ffdrive.core.catalogue import Catalogue
from ffdrive.processing.fingerprint import phash_of
from ffdrive.core.models import SlideRecord
from ffdrive.engines import configured
from ffdrive.engines.ocr.interface import OcrEngine
from ffdrive.core.words import numbers_conflict, same_words, words_in_common
from ffdrive.processing.pictures import save_picture

SEARCH_DISTANCE = 12  # fingerprints within this many bits are checked further
SURE_DISTANCE = 6  # when the words cannot tell, fingerprints this close are the same slide
PIXEL_DELTA = 40  # grey levels: a pixel has changed when it differs by more than this
NEARLY_IDENTICAL = 0.01  # two pictures of one slide differ in fewer than this share of pixels: the mouse pointer


@dataclass(frozen=True)
class MatchResult:
    slide_id: int
    found: bool  # True when the slide was already in the catalogue
    # Why, for the processing log; left out of ==, which keeps meaning "this slide, found or not". A reason names
    # where the slide came from ("PDF page" or "seen before") and what showed it is the same, or is "new slide".
    reason: str = field(default="new slide", compare=False)
    distance: int | None = field(default=None, compare=False)  # fingerprint bits from the slide matched, or the nearest
    similarity: float | None = field(default=None, compare=False)  # the share of words in common with that slide
    unread_share: float | None = field(default=None, compare=False)  # for a new slide: how much is not in its text


def find_or_add_slide(catalogue: Catalogue, recording_id: int, image_bgr: np.ndarray, text: str, *,
                      slides_dir: Path, ocr: OcrEngine | None = None) -> MatchResult:
    """The catalogue slide this picture shows, or a new slide saved as a lossless WebP; with why, for the log. A new
    slide is read closely by `ocr`, else by the configured OCR engine."""
    phash = phash_of(image_bgr)
    nearest: tuple[int, float | None] | None = None  # the closest slide's distance and words in common
    for slide_id, distance in catalogue.find_slides_by_fingerprint(phash, SEARCH_DISTANCE):  # closest first
        slide = catalogue.get_slide(slide_id)
        similarity = words_in_common(text, slide.text)
        nearest = nearest or (distance, similarity)
        why = _why_same(image_bgr, text, slide, distance)
        if why is None:
            continue
        if slide.page_number is None and (slide.image_path is None or not slide.image_path.exists()):
            # an earlier run stopped before this slide's picture was written: write it now
            catalogue.set_slide_image(slide_id, save_picture(image_bgr, slides_dir, slide_id))
        origin = _origin(catalogue, slide)
        return MatchResult(slide_id, True, f"{origin}, {why}", distance, similarity)
    slide_id = catalogue.add_slide(recording_id, phash, text)
    catalogue.set_slide_image(slide_id, save_picture(image_bgr, slides_dir, slide_id))
    reading = (ocr or configured().ocr).read_closely(image_bgr)  # once per new slide: its words at double size, and what they leave out
    catalogue.set_reading(slide_id, reading.text, reading.unread_share)
    distance, similarity = nearest or (None, None)
    return MatchResult(slide_id, False, "new slide", distance, similarity, reading.unread_share)


def _origin(catalogue: Catalogue, slide: SlideRecord) -> str:
    """Where a slide found again came from, for the log: a PDF's page, a deck's slide, or an earlier recording."""
    if slide.page_number is None:
        return "seen before"
    return "PowerPoint slide" if catalogue.source(slide.origin_source_id).kind == "pptx" else "PDF page"


def _why_same(image_bgr: np.ndarray, text: str, slide: SlideRecord, distance: int) -> str | None:
    """What shows the picture is this slide, or None when it is not."""
    verdict = same_words(text, slide.text)
    if verdict:
        return "words agree"
    if verdict is None:  # too few words to tell
        return "few words, close fingerprint" if distance <= SURE_DISTANCE else None
    if not numbers_conflict(text, slide.text) and _nearly_identical(image_bgr, slide.image_path):
        return "words wavered, pictures nearly identical"  # the reading wavered; the pictures decide
    return None


def _nearly_identical(image_bgr: np.ndarray, stored: Path | None) -> bool:
    """Whether a picture is the stored picture of a slide but for a few pixels, such as the mouse pointer.
    A table of small words reads differently each time, while its pictures stay the same."""
    if stored is None or not stored.exists():
        return False
    other = cv2.imread(str(stored))
    if other is None:
        return False
    if other.shape != image_bgr.shape:
        other = cv2.resize(other, (image_bgr.shape[1], image_bgr.shape[0]), interpolation=cv2.INTER_AREA)
    a = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY).astype(np.int16)
    b = cv2.cvtColor(other, cv2.COLOR_BGR2GRAY).astype(np.int16)
    return (np.abs(a - b) > PIXEL_DELTA).mean() < NEARLY_IDENTICAL

