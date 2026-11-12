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
MIN_CONFIDENCE = 60  # Tesseract's confidence, 0 to 100: slide text reads at 85-96, junk read from drawings far lower


def ocr_text(image_bgr: np.ndarray) -> str:
    """The words Tesseract reads with confidence on a picture, in English, one line of the slide per line.

    A drawing or a diagram is read as junk ("Tae", "EMER 4") that changes from one picture to the next;
    leaving out the words Tesseract is unsure of keeps the text of one slide the same every time.
    """
    data = pytesseract.image_to_data(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB), lang="eng",
                                     output_type=pytesseract.Output.DICT)
    lines: dict[tuple[int, int, int], list[str]] = {}
    for word, conf, block, paragraph, line in zip(data["text"], data["conf"], data["block_num"], data["par_num"],
                                                  data["line_num"]):
        if word.strip() and float(conf) >= MIN_CONFIDENCE:
            lines.setdefault((block, paragraph, line), []).append(word.strip())
    return "\n".join(" ".join(words) for words in lines.values())


def words_of(text: str) -> list[str]:
    """Lowercase words and numbers, in order."""
    return _WORD.findall(text.lower())


def _is_number(word: str) -> bool:
    """A word with a digit and at most 3 letters, such as 120, q1, 120k or fy2025. A longer word with a
    digit in it is a reading slip, such as "2econd" for "second", and counts as a word."""
    return any(c.isdigit() for c in word) and sum(c.isalpha() for c in word) <= 3


def numbers_conflict(a: str, b: str) -> bool:
    """Whether each text has a number the other lacks, as "Quarter 1 ... 120" and "Quarter 2 ... 150" do.
    When only one side lacks a number, the reading missed it ("Ethernet IEEE" for "Ethernet IEEE 802.3")."""
    na = Counter(w for w in words_of(a) if _is_number(w))
    nb = Counter(w for w in words_of(b) if _is_number(w))
    return bool(na - nb) and bool(nb - na)


def words_in_common(a: str, b: str) -> float | None:
    """The share of words two texts have in common, from 0 to 1, repeats counted; None when either has no words."""
    wa, wb = words_of(a), words_of(b)
    if not wa or not wb:
        return None
    return 2 * sum((Counter(wa) & Counter(wb)).values()) / (len(wa) + len(wb))


def same_words(a: str, b: str) -> bool | None:
    """Whether two texts are the same slide's words, allowing for a few reading slips.

    Numbers must not conflict, so "Q1 ... 120k" and "Q2 ... 150k" are different. When either text has
    fewer than 3 words, different words mean different slides, and the same words give no answer (None):
    then the fingerprints decide.
    """
    wa, wb = words_of(a), words_of(b)
    if numbers_conflict(a, b):
        return False
    if len(wa) < MIN_WORDS or len(wb) < MIN_WORDS:
        return None if Counter(wa) == Counter(wb) else False
    return words_in_common(a, b) >= SAME_SHARE
