"""Reading text from pictures, and comparing texts word by word."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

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


# A new slide is read once more, closely: at double size, where small but sharp text reads far better. Matching keeps
# the plain reading, so no decision about which slide a picture shows changes.
CLOSE_SCALE = 2
UNREAD_FLAG = 0.3  # share of a slide's drawn lines outside the words read, from which it counts as partly read
FOOTER_SHARE = 0.15  # the bottom of a slide holds its template (logo, footer): left out of that share
MIN_DRAWN = 200  # edge pixels; with fewer, nothing is drawn worth judging


@dataclass(frozen=True)
class Reading:
    text: str  # the words read clearly, one line of the slide per line
    unread_share: float  # of what is drawn on the slide, the share those words leave out: diagrams, pictures, tiny text


def read_closely(image_bgr: np.ndarray) -> Reading:
    """A slide's words read at double size, and how much of what is drawn on it they leave out.

    What is drawn is the slide's edges: lines, shapes and letters alike. Edges inside the box of a word read
    clearly are explained by that word; the rest belong to a diagram, a picture, or text too small or unclear to
    read. Words with no letter or digit, such as "=" or "|", are reading slips on lines, never words.
    """
    height, width = image_bgr.shape[:2]
    big = cv2.resize(image_bgr, None, fx=CLOSE_SCALE, fy=CLOSE_SCALE, interpolation=cv2.INTER_CUBIC)
    data = pytesseract.image_to_data(cv2.cvtColor(big, cv2.COLOR_BGR2RGB), lang="eng",
                                     output_type=pytesseract.Output.DICT)
    lines: dict[tuple[int, int, int], list[str]] = {}
    explained = np.zeros((height, width), bool)
    for i, word in enumerate(data["text"]):
        word = word.strip()
        if not word or float(data["conf"][i]) < MIN_CONFIDENCE or not any(c.isalnum() for c in word):
            continue
        lines.setdefault((data["block_num"][i], data["par_num"][i], data["line_num"][i]), []).append(word)
        x, y, w, h = (round(data[key][i] / CLOSE_SCALE) for key in ("left", "top", "width", "height"))
        margin = max(2, h // 3)
        explained[max(0, y - margin):y + h + margin, max(0, x - margin):x + w + margin] = True
    edges = cv2.Canny(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY), 40, 120) > 0
    edges[int(height * (1 - FOOTER_SHARE)):, :] = False
    drawn = int(edges.sum())
    share = float((edges & ~explained).sum() / drawn) if drawn >= MIN_DRAWN else 0.0
    return Reading("\n".join(" ".join(words) for words in lines.values()), round(share, 3))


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
