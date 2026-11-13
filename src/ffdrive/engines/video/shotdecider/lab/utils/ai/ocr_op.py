"""Words on a picture, line by line with their boxes: Tesseract, the reader ffdrive already uses, in place of the
original's RapidOCR. The class keeps the original's name and methods, so the workers call it as they did."""

from __future__ import annotations

from statistics import mean
from typing import Self

import cv2
import numpy as np
import pytesseract

from ffdrive.engines.video.shotdecider.lab.contracts.schemas import OcrTextBox

LANGUAGE = "eng"  # as ffdrive's own Tesseract engine reads
MIN_CONFIDENCE = 30.0  # Tesseract's word confidence, 0 to 100: below it a "word" is mostly noise


class OcrOperator:
    """Each line Tesseract reads, with its mean word confidence (0 to 1) and its box, in reading order."""

    def load(self) -> Self:
        return self  # Tesseract runs as a program: nothing to load

    def detect_and_read(self, image_bgr: np.ndarray) -> tuple[OcrTextBox, ...]:
        if image_bgr.size == 0:
            return ()
        h, w = image_bgr.shape[:2]
        data = pytesseract.image_to_data(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB), lang=LANGUAGE,
                                         output_type=pytesseract.Output.DICT)
        lines: dict[tuple[int, int, int], list[int]] = {}
        for i, word in enumerate(data["text"]):
            if str(word).strip() and float(data["conf"][i]) >= MIN_CONFIDENCE:
                lines.setdefault((data["block_num"][i], data["par_num"][i], data["line_num"][i]), []).append(i)
        return tuple(_line(data, words, w, h) for _, words in sorted(lines.items()))

    def close(self) -> None:
        pass

    def __enter__(self) -> Self:
        return self.load()

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()


def _line(data: dict, words: list[int], w: int, h: int) -> OcrTextBox:
    x0 = max(0, min(data["left"][i] for i in words))
    y0 = max(0, min(data["top"][i] for i in words))
    x1 = min(w, max(data["left"][i] + data["width"][i] for i in words))
    y1 = min(h, max(data["top"][i] + data["height"][i] for i in words))
    return OcrTextBox(
        text=" ".join(str(data["text"][i]).strip() for i in words),
        confidence=round(mean(float(data["conf"][i]) for i in words) / 100.0, 4),
        norm_box=(round(x0 / w, 4), round(y0 / h, 4), round(x1 / w, 4), round(y1 / h, 4)),
        pixel_box=(x0, y0, x1, y1),
    )
