"""Today's OCR engine: Tesseract, through pytesseract. Its options: none."""

from __future__ import annotations

import numpy as np

from ffdrive.engines.ocr.interface import OcrEngine, Reading
from ffdrive.engines.ocr.tesseract.reading import ocr_text, read_closely


class TesseractOcr:
    def read(self, picture: np.ndarray) -> str:
        return ocr_text(picture)

    def read_closely(self, picture: np.ndarray) -> Reading:
        return read_closely(picture)


def create(options: dict) -> OcrEngine:
    return TesseractOcr()
