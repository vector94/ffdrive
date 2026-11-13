"""What every OCR engine must do, whichever it is: read large words, read nothing where nothing is drawn, and read
closely with the share of the picture its words leave out."""
import cv2
import numpy as np
import pytest

from ffdrive.core.settings import DEFAULT_ENGINES, Settings
from ffdrive.engines import available, load
from ffdrive.engines.ocr.interface import Reading

WHITE = np.full((400, 1200, 3), 255, np.uint8)


def picture_with(words: str) -> np.ndarray:
    picture = WHITE.copy()
    cv2.putText(picture, words, (40, 230), cv2.FONT_HERSHEY_SIMPLEX, 3, (0, 0, 0), 6)
    return picture


@pytest.fixture(params=available("ocr"))
def engine(request):
    return load("ocr", Settings({**DEFAULT_ENGINES, "ocr": request.param}, {}))


def test_todays_ocr_engine_is_there():
    assert DEFAULT_ENGINES["ocr"] in available("ocr")


def test_an_ocr_engine_reads_large_words(engine):
    assert "launch plan" in " ".join(engine.read(picture_with("Launch plan")).lower().split())


def test_an_ocr_engine_reads_nothing_on_a_white_picture(engine):
    assert engine.read(WHITE).strip() == ""


def test_reading_closely_gives_the_words_and_the_share_left_unread(engine):
    reading = engine.read_closely(picture_with("Launch plan"))
    assert isinstance(reading, Reading) and 0 <= reading.unread_share <= 1
    assert "launch" in reading.text.lower()
