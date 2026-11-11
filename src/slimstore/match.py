"""Step 3, pass 3: join build steps, then look for the same slide in the catalogue."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from slimstore.catalogue import Catalogue
from slimstore.fingerprint import phash_of
from slimstore.stretches import Stretch
from slimstore.text import same_words, words_of

BUILD_GAP_S = 0.5  # a build step is followed by the next step within this many seconds
SEARCH_DISTANCE = 12  # fingerprints within this many bits are checked further
SURE_DISTANCE = 6  # when the words cannot tell, fingerprints this close are the same slide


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
    return we.total() < wl.total() and not (we - wl)


def merge_builds(candidates: list[SlideCandidate]) -> list[SlideCandidate]:
    """Join each run of build steps into its complete slide, from the first step's start to the last step's end."""
    out: list[SlideCandidate] = []
    for cand in candidates:
        if out and _is_build_step(out[-1], cand):
            first = out.pop()
            cand = SlideCandidate(Stretch(first.stretch.start_s, cand.stretch.end_s), cand.image, cand.text)
        out.append(cand)
    return out


def find_or_add_slide(catalogue: Catalogue, recording_id: int, image_bgr: np.ndarray, text: str, *,
                      slides_dir: Path) -> MatchResult:
    """The catalogue slide this picture shows, or a new slide saved as a lossless WebP."""
    phash = phash_of(image_bgr)
    for slide_id, distance in catalogue.find_slides_by_fingerprint(phash, SEARCH_DISTANCE):
        verdict = same_words(text, catalogue.get_slide(slide_id).text)
        if verdict or (verdict is None and distance <= SURE_DISTANCE):
            return MatchResult(slide_id=slide_id, found=True)
    slide_id = catalogue.add_slide(recording_id, phash, text)
    slides_dir.mkdir(parents=True, exist_ok=True)
    path = slides_dir / f"{slide_id}.webp"
    Image.fromarray(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)).save(path, format="WEBP", lossless=True)
    catalogue.set_slide_image(slide_id, path)
    return MatchResult(slide_id=slide_id, found=False)
