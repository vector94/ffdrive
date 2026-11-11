"""Reading text from pictures, and comparing texts word by word."""

from __future__ import annotations

import re
from collections import Counter

import cv2
import numpy as np
import pytesseract

_WORD = re.compile(r"[a-z0-9]+")
MIN_WORDS = 3  # with fewer words on either side, only identical words count as the same
SAME_SHARE = 0.85  # share of words two texts must have in common to be the same


def ocr_text(image_bgr: np.ndarray) -> str:
    """The text Tesseract reads on a picture, in English."""
    return pytesseract.image_to_string(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB), lang="eng")


def words_of(text: str) -> list[str]:
    """Lowercase words and numbers, in order."""
    return _WORD.findall(text.lower())


def _is_number(word: str) -> bool:
    """A word with a digit and at most 3 letters, such as 120, q1, 120k or fy2025. A longer word with a
    digit in it is a reading slip, such as "2econd" for "second", and counts as a word."""
    return any(c.isdigit() for c in word) and sum(c.isalpha() for c in word) <= 3


def same_words(a: str, b: str) -> bool | None:
    """Whether two texts are the same slide's words, allowing for a few reading slips.

    Numbers must match exactly, so "Q1 ... 120k" and "Q2 ... 150k" are different. When either text has
    fewer than 3 words, different words mean different slides, and the same words give no answer (None):
    then the fingerprints decide.
    """
    wa, wb = words_of(a), words_of(b)
    if Counter(w for w in wa if _is_number(w)) != Counter(w for w in wb if _is_number(w)):
        return False
    if len(wa) < MIN_WORDS or len(wb) < MIN_WORDS:
        return None if Counter(wa) == Counter(wb) else False
    common = sum((Counter(wa) & Counter(wb)).values())
    return 2 * common / (len(wa) + len(wb)) >= SAME_SHARE
