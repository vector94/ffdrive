"""Step 3, pass 3: join build steps, then look for the same slide in the catalogue."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from ffdrive.core.catalogue import Catalogue
from ffdrive.processing.fingerprint import phash_of
from ffdrive.core.models import SlideRecord
from ffdrive.engines import configured
from ffdrive.engines.ocr.interface import OcrEngine
from ffdrive.core.words import MIN_WORDS, numbers_conflict, same_words, words_in_common, words_of
from ffdrive.processing.pdfs import render_page
from ffdrive.processing.pictures import save_picture

SEARCH_DISTANCE = 12  # fingerprints within this many bits are checked further
GEOMETRY_DISTANCE = 22  # wider visual recall for Teams-framed or annotated slides verified by ORB homography
SURE_DISTANCE = 6  # when the words cannot tell, fingerprints this close are the same slide
PIXEL_DELTA = 40  # grey levels: a pixel has changed when it differs by more than this
NEARLY_IDENTICAL = 0.01  # two pictures of one slide differ in fewer than this share of pixels: the mouse pointer
MIN_ORB_INLIERS = 25
MIN_ORB_INLIER_RATIO = 0.45
MIN_INLIER_AREA_SHARE = 0.08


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
    for slide_id, distance in _fallback_candidates(catalogue, phash, text):
        slide = catalogue.get_slide(slide_id)
        similarity = words_in_common(text, slide.text)
        why = _why_same_framed_or_inked(catalogue, image_bgr, text, slide, distance)
        if why is None:
            continue
        if slide.page_number is None and (slide.image_path is None or not slide.image_path.exists()):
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


def _fallback_candidates(catalogue: Catalogue, phash: int, text: str) -> list[tuple[int, int]]:
    """Wider visual and lexical slide candidates when Teams window chrome or live presenter ink shifts pHash/OCR."""
    seen: set[int] = set()
    candidates: list[tuple[int, int]] = []
    for slide_id, distance in catalogue.find_slides_by_fingerprint(phash, GEOMETRY_DISTANCE):
        seen.add(slide_id)
        candidates.append((slide_id, distance))
    for slide_id in catalogue.find_slides_by_words(text, limit=12):
        if slide_id in seen:
            continue
        seen.add(slide_id)
        slide = catalogue.get_slide(slide_id)
        distance = int(np.bitwise_count(np.uint64(phash) ^ np.uint64(slide.phash)))
        candidates.append((slide_id, distance))
    return candidates


def _why_same_framed_or_inked(
    catalogue: Catalogue, image_bgr: np.ndarray, text: str, slide: SlideRecord, distance: int
) -> str | None:
    """Verify whether `image_bgr` shows `slide` inside window chrome or under live presenter annotations."""
    if numbers_conflict(text, slide.text):
        return None
    if same_words(text, slide.text) is True:
        if distance <= GEOMETRY_DISTANCE:
            return "words agree"
        if _same_geometry(image_bgr, _slide_picture(catalogue, slide)):
            return "words and layout agree"
    if _lexical_corroboration(text, slide.text) and _same_geometry(image_bgr, _slide_picture(catalogue, slide)):
        return "layout agrees despite framing or annotations"
    return None


def _lexical_corroboration(frame_text: str, slide_text: str) -> bool:
    """Require meaningful shared wording so two unrelated slides on one visual template never merge."""
    common = words_in_common(frame_text, slide_text)
    if common is not None and common >= 0.45:
        return True
    slide_words = words_of(slide_text)
    if len(slide_words) < MIN_WORDS:
        return False
    shared = sum((Counter(words_of(frame_text)) & Counter(slide_words)).values())
    return (shared / len(slide_words)) >= 0.60


def _slide_picture(catalogue: Catalogue, slide: SlideRecord) -> np.ndarray | None:
    """Load the stored BGR image of a slide, or render its PDF page on demand."""
    if slide.image_path is not None and slide.image_path.exists():
        return cv2.imread(str(slide.image_path))
    if slide.page_number is not None:
        source = catalogue.source(slide.origin_source_id)
        if source.kind == "pdf" and source.path.exists():
            try:
                with pymupdf.open(source.path) as doc:
                    if 1 <= slide.page_number <= doc.page_count:
                        return render_page(doc[slide.page_number - 1], 960)
            except Exception:
                return None
    return None


def _resize_max_width(image_bgr: np.ndarray, max_width: int = 960) -> np.ndarray:
    h, w = image_bgr.shape[:2]
    if w <= max_width:
        return image_bgr
    scale = max_width / w
    return cv2.resize(image_bgr, (max_width, max(1, round(h * scale))), interpolation=cv2.INTER_AREA)


def _same_geometry(image_bgr: np.ndarray, stored_bgr: np.ndarray | None) -> bool:
    """Planar ORB + Lowe-ratio + RANSAC homography check tolerant to window framing and partial pen ink."""
    if stored_bgr is None:
        return False
    g1 = cv2.cvtColor(_resize_max_width(image_bgr), cv2.COLOR_BGR2GRAY)
    g2 = cv2.cvtColor(_resize_max_width(stored_bgr), cv2.COLOR_BGR2GRAY)
    orb = cv2.ORB_create(nfeatures=600)
    kp1, des1 = orb.detectAndCompute(g1, None)
    kp2, des2 = orb.detectAndCompute(g2, None)
    if des1 is None or des2 is None or len(kp1) < MIN_ORB_INLIERS or len(kp2) < MIN_ORB_INLIERS:
        return False
    raw_matches = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(des1, des2, k=2)
    good = [pair[0] for pair in raw_matches if len(pair) == 2 and pair[0].distance < 0.75 * pair[1].distance]
    if len(good) < MIN_ORB_INLIERS:
        return False
    pts1 = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    pts2 = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    homography, mask = cv2.findHomography(pts1, pts2, cv2.RANSAC, 5.0)
    if homography is None or mask is None:
        return False
    inliers = mask.ravel().astype(bool)
    n_inliers = int(inliers.sum())
    if n_inliers < MIN_ORB_INLIERS or (n_inliers / len(good)) < MIN_ORB_INLIER_RATIO:
        return False
    pts_in = pts2[inliers, 0, :]
    span_w = float(pts_in[:, 0].max() - pts_in[:, 0].min())
    span_h = float(pts_in[:, 1].max() - pts_in[:, 1].min())
    h2, w2 = g2.shape[:2]
    return (span_w * span_h) >= MIN_INLIER_AREA_SHARE * (w2 * h2)


