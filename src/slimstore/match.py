"""Step 3, pass 3: join build steps, then look for the same slide in the catalogue."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from slimstore.catalogue import Catalogue
from slimstore.fingerprint import phash_of
from slimstore.stretches import Stretch
from slimstore.text import numbers_conflict, same_words, words_of

BUILD_GAP_S = 0.5  # a build step is followed by the next step within this many seconds
SEARCH_DISTANCE = 12  # fingerprints within this many bits are checked further
SURE_DISTANCE = 6  # when the words cannot tell, fingerprints this close are the same slide
PIXEL_DELTA = 40  # grey levels: a pixel has changed when it differs by more than this
STILL_SHOWN_SHARE = 0.9  # a build step keeps at least this share of what the earlier step showed
NEARLY_IDENTICAL = 0.01  # two pictures of one slide differ in fewer than this share of pixels: the mouse pointer


@dataclass(eq=False)
class SlideCandidate:
    stretch: Stretch
    image: np.ndarray
    text: str


@dataclass(frozen=True)
class MatchResult:
    slide_id: int
    found: bool  # True when the slide was already in the catalogue


def _is_build_step(earlier: SlideCandidate, later: SlideCandidate) -> bool:
    """The later picture is the earlier one with more points shown: its words contain the earlier words."""
    if abs(later.stretch.start_s - earlier.stretch.end_s) > BUILD_GAP_S:
        return False
    we, wl = Counter(words_of(earlier.text)), Counter(words_of(later.text))
    if not we:  # a picture with no text could be a chart; never fold it away
        return False
    return we.total() < wl.total() and not (we - wl) and _still_shown(earlier.image, later.image)


def _still_shown(earlier: np.ndarray, later: np.ndarray) -> bool:
    """Whether the later picture still shows what was drawn on the earlier one, as a build step does.
    A chart followed by a slide that repeats its title is no build step: the chart is gone."""
    if earlier.shape != later.shape:
        return False
    a = cv2.cvtColor(earlier, cv2.COLOR_BGR2GRAY).astype(np.int16)
    b = cv2.cvtColor(later, cv2.COLOR_BGR2GRAY).astype(np.int16)
    drawn = np.abs(a - int(np.median(a))) > PIXEL_DELTA
    if not drawn.any():
        return True
    kept = drawn & (np.abs(a - b) <= PIXEL_DELTA)
    return kept.sum() >= STILL_SHOWN_SHARE * drawn.sum()


def merge_builds(candidates: list[SlideCandidate]) -> list[SlideCandidate]:
    """Join each run of build steps into its complete slide, from the first step's start to the last step's end."""
    return list(iter_merge_builds(candidates))


def iter_merge_builds(candidates: Iterable[SlideCandidate]) -> Iterator[SlideCandidate]:
    """The same, one candidate at a time: each is given out as soon as the next one shows it is complete."""
    held: SlideCandidate | None = None
    for cand in candidates:
        if held is not None and _is_build_step(held, cand):
            cand = SlideCandidate(Stretch(held.stretch.start_s, cand.stretch.end_s, cand.stretch.picture_s),
                                  cand.image, cand.text)
        elif held is not None:
            yield held
        held = cand
    if held is not None:
        yield held


def find_or_add_slide(catalogue: Catalogue, recording_id: int, image_bgr: np.ndarray, text: str, *,
                      slides_dir: Path) -> MatchResult:
    """The catalogue slide this picture shows, or a new slide saved as a lossless WebP."""
    phash = phash_of(image_bgr)
    for slide_id, distance in catalogue.find_slides_by_fingerprint(phash, SEARCH_DISTANCE):
        slide = catalogue.get_slide(slide_id)
        verdict = same_words(text, slide.text)
        same = verdict or (verdict is None and distance <= SURE_DISTANCE)
        if not same and verdict is False and not numbers_conflict(text, slide.text):
            same = _nearly_identical(image_bgr, slide.image_path)  # the reading wavered; the pictures decide
        if same:
            if slide.page_number is None and (slide.image_path is None or not slide.image_path.exists()):
                # an earlier run stopped before this slide's picture was written: write it now
                catalogue.set_slide_image(slide_id, _save_picture(image_bgr, slides_dir, slide_id))
            return MatchResult(slide_id=slide_id, found=True)
    slide_id = catalogue.add_slide(recording_id, phash, text)
    catalogue.set_slide_image(slide_id, _save_picture(image_bgr, slides_dir, slide_id))
    return MatchResult(slide_id=slide_id, found=False)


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


def _save_picture(image_bgr: np.ndarray, slides_dir: Path, slide_id: int) -> Path:
    slides_dir.mkdir(parents=True, exist_ok=True)
    path = slides_dir / f"{slide_id}.webp"
    Image.fromarray(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)).save(path, format="WEBP", lossless=True)
    return path

