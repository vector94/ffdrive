"""Reading text from pictures, and comparing texts word by word."""

from __future__ import annotations

import re

import cv2
import numpy as np
import pytesseract

_WORD = re.compile(r"[a-z0-9]+")


def ocr_text(image_bgr: np.ndarray) -> str:
    """The text Tesseract reads on a picture, in English."""
    return pytesseract.image_to_string(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB), lang="eng")


def words_of(text: str) -> list[str]:
    """Lowercase words and numbers, in order."""
    return _WORD.findall(text.lower())
