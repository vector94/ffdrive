"""Reading a new slide closely: its words at double size, and how much of what is drawn on it is not in them.

A slide that holds a diagram, a picture or text too small to read is flagged as only partly read, so whoever
checks the results, and later whoever searches, knows its text is not the whole slide.
"""

import cv2
import numpy as np
import pytesseract

from ffdrive.engines.ocr.tesseract.reading import ocr_text, read_closely
from ffdrive.core.words import UNREAD_FLAG, words_of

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


def test_ocr_reads_a_clear_slide():
    img = np.full((720, 960, 3), 255, np.uint8)
    cv2.putText(img, "Launch plan", (100, 360), cv2.FONT_HERSHEY_SIMPLEX, 3, (0, 0, 0), 6)
    assert "launch" in words_of(ocr_text(img))


def test_text_keeps_only_the_words_it_reads_with_confidence(monkeypatch):
    # Tesseract reads drawings as junk ("Tae") with low confidence; slide text reads at 85 to 96
    data = {"text": ["Ethernet", "IEEE", "802.3", "", "Tae", "Drafted", "on"], "conf": [95, 93, 90, -1, 31, 91, 88],
            "block_num": [1, 1, 1, 1, 2, 3, 3], "par_num": [1] * 7, "line_num": [1] * 7}
    monkeypatch.setattr(pytesseract, "image_to_data", lambda *a, **kw: data)
    assert ocr_text(np.zeros((10, 10, 3), np.uint8)) == "Ethernet IEEE 802.3\nDrafted on"


def test_dark_mode_low_res_diagram_and_white_overlay_card_are_read_accurately():
    dark = np.full((360, 640, 3), (20, 14, 11), dtype=np.uint8)
    cv2.rectangle(dark, (28, 70), (300, 300), (210, 190, 30), 2)
    cv2.putText(dark, "EXECUTION TRACING", (44, 130), FONT, 0.62, (235, 220, 70), 2)
    cv2.putText(dark, "Prompt tools output", (44, 185), FONT, 0.52, (190, 200, 205), 1)
    cv2.rectangle(dark, (332, 70), (612, 300), (75, 65, 85), 1)
    cv2.putText(dark, "EVALUATION TESTING", (348, 130), FONT, 0.60, (125, 118, 138), 2)

    plain_words = set(words_of(ocr_text(dark)))
    close_words = set(words_of(read_closely(dark).text))
    assert {"execution", "tracing", "evaluation", "testing"} <= plain_words
    assert {"execution", "tracing", "evaluation", "testing"} <= close_words

    # Dark studio background with a bright white lower-third broadcast card holding black text
    studio = np.full((360, 640, 3), 28, dtype=np.uint8)
    cv2.rectangle(studio, (36, 236), (596, 336), (245, 245, 245), -1)
    cv2.putText(studio, "Dr. Anna Lindqvist", (56, 278), FONT, 0.95, (10, 10, 10), 2)
    cv2.putText(studio, "Radio Unit 4490 Lead", (56, 318), FONT, 0.85, (20, 20, 20), 2)
    assert {"lindqvist", "4490"} <= set(words_of(ocr_text(studio)))
    assert {"lindqvist", "4490"} <= set(words_of(read_closely(studio).text))

