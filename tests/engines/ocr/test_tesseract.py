"""Reading a new slide closely: its words at double size, and how much of what is drawn on it is not in them.

A slide that holds a diagram, a picture or text too small to read is flagged as only partly read, so whoever
checks the results, and later whoever searches, knows its text is not the whole slide.
"""

import cv2
import numpy as np

from ffdrive.engines.ocr.tesseract.reading import read_closely
from ffdrive.processing.words import UNREAD_FLAG

FONT = cv2.FONT_HERSHEY_SIMPLEX


def slide(*lines: tuple[str, float]) -> np.ndarray:
    picture = np.full((540, 960, 3), 255, np.uint8)
    for n, (text, scale) in enumerate(lines):
        cv2.putText(picture, text, (60, 90 + 70 * n), FONT, scale, (0, 0, 0), 2)
    return picture


def test_a_slide_of_plain_words_is_read_in_full():
    reading = read_closely(slide(("Launch plan", 2.0), ("The launch moves to the second quarter", 1.0),
                                 ("The budget is set in June", 1.0)))
    assert "Launch plan" in reading.text and "second quarter" in reading.text
    assert reading.unread_share < UNREAD_FLAG


def test_a_diagram_with_labels_too_small_to_read_is_only_partly_read():
    picture = slide(("Medium Access Control", 1.6))
    for row in range(4):  # a flowchart: boxes whose labels are a few pixels high, as in a lecture recording
        for column in range(4):
            x, y = 80 + 210 * column, 150 + 70 * row
            cv2.rectangle(picture, (x, y), (x + 170, y + 40), (0, 0, 0), 2)
            cv2.putText(picture, "assemble frame", (x + 10, y + 24), FONT, 0.18, (0, 0, 0), 1)
            cv2.arrowedLine(picture, (x + 85, y + 40), (x + 85, y + 68), (0, 0, 0), 1)
    reading = read_closely(picture)
    assert "Medium Access Control" in reading.text
    assert reading.unread_share >= UNREAD_FLAG


def test_the_footer_is_left_out():
    picture = slide(("Launch plan", 2.0), ("The launch moves to the second quarter", 1.0))
    for x in range(40, 920, 30):  # a busy logo strip along the bottom, as a slide template has
        cv2.circle(picture, (x, 510), 10, (0, 0, 0), 2)
    assert read_closely(picture).unread_share < UNREAD_FLAG


def test_an_empty_picture_has_nothing_unread():
    reading = read_closely(np.full((540, 960, 3), 255, np.uint8))
    assert (reading.text, reading.unread_share) == ("", 0.0)


def test_symbols_alone_are_not_words():
    text = read_closely(slide(("Launch plan", 2.0), ("=  |  =", 1.4))).text
    assert "Launch plan" in text and "=" not in text and "|" not in text
