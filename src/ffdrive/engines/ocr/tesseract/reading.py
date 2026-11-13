"""Tesseract: reading the words on a picture, plainly, and closely at double size."""

from __future__ import annotations

import cv2
import numpy as np
import pytesseract

from ffdrive.engines.ocr.interface import Reading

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
FOOTER_SHARE = 0.15  # the bottom of a slide holds its template (logo, footer): left out of that share
MIN_DRAWN = 200  # edge pixels; with fewer, nothing is drawn worth judging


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
