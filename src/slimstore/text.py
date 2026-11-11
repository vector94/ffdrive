"""Reading text from pictures, and comparing texts word by word."""

from __future__ import annotations

import re
from collections import Counter

import cv2
import numpy as np
import pytesseract

_WORD = re.compile(r"[a-z0-9]+")
MIN_WORDS = 3  # with fewer words on either side, the words give no answer
SAME_SHARE = 0.85  # share of words two texts must have in common to be the same


def ocr_text(image_bgr: np.ndarray) -> str:
    """The text Tesseract reads on a picture, in English."""
    return pytesseract.image_to_string(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB), lang="eng")


def words_of(text: str) -> list[str]:
    """Lowercase words and numbers, in order."""
    return _WORD.findall(text.lower())


def same_words(a: str, b: str) -> bool | None:
    """Whether two texts are the same slide's words, allowing for a few reading slips.

    Numbers must match exactly, so "Quarter 1 ... 120" and "Quarter 2 ... 150" are different.
    None when either text has fewer than 3 words: then the words cannot tell.
    """
    wa, wb = words_of(a), words_of(b)
    if len(wa) < MIN_WORDS or len(wb) < MIN_WORDS:
        return None
    if Counter(w for w in wa if w.isdigit()) != Counter(w for w in wb if w.isdigit()):
        return False
    common = sum((Counter(wa) & Counter(wb)).values())
    return 2 * common / (len(wa) + len(wb)) >= SAME_SHARE
