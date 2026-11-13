import cv2
import numpy as np
import pytesseract
from PIL import Image

from ffdrive.core.models import ScreenKind
from ffdrive.screen import classify, is_blank, remove_black_borders, save_thumbnail
from ffdrive.stretches import Stretch, capture
from ffdrive.engines.ocr.tesseract.reading import ocr_text
from ffdrive.processing.words import words_of


def black_with_small_text():
    img = np.zeros((720, 1280, 3), np.uint8)
    cv2.putText(img, "Connecting...", (20, 700), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
    return img


def letterboxed_title_slide():
    img = np.zeros((720, 1280, 3), np.uint8); img[:, 160:1120] = 255
    cv2.putText(img, "Title only", (300, 380), cv2.FONT_HERSHEY_SIMPLEX, 3, (0, 0, 0), 6)
    return img


def test_black_screen_with_small_text_is_blank():
    assert is_blank(black_with_small_text())


def test_title_only_slide_is_not_blank():
    assert not is_blank(letterboxed_title_slide())


def test_black_borders_are_removed():
    assert remove_black_borders(letterboxed_title_slide()).shape == (720, 960, 3)


def test_borders_stay_when_too_little_would_remain():
    img = black_with_small_text()
    assert remove_black_borders(img).shape == img.shape


def test_blank_is_decided_before_borders_are_removed():
    kind, _ = classify(black_with_small_text(), face_boxes=lambda i: [], ocr=lambda i: "Connecting")
    assert kind is ScreenKind.BLANK


def test_speaker_only_needs_faces_and_little_text():
    big_face = lambda i: [(0, 0, 500, 500)]
    assert classify(letterboxed_title_slide(), face_boxes=big_face, ocr=lambda i: "")[0] is ScreenKind.SPEAKER_ONLY
    team = "our team members are listed on this slide today"
    assert classify(letterboxed_title_slide(), face_boxes=big_face, ocr=lambda i: team)[0] is ScreenKind.SLIDE


def test_slide_comes_back_without_borders():
    kind, img = classify(letterboxed_title_slide(), face_boxes=lambda i: [], ocr=lambda i: "Title only")
    assert kind is ScreenKind.SLIDE and img.shape == (720, 960, 3)


def test_thumbnail_is_a_small_webp(tmp_path):
    p = save_thumbnail(letterboxed_title_slide(), tmp_path / "t" / "x.webp")
    im = Image.open(p)
    assert im.format == "WEBP" and im.size == (320, 180)


def test_ocr_reads_a_clear_slide():
    img = np.full((720, 960, 3), 255, np.uint8)
    cv2.putText(img, "Launch plan", (100, 360), cv2.FONT_HERSHEY_SIMPLEX, 3, (0, 0, 0), 6)
    assert "launch" in words_of(ocr_text(img))


def test_a_title_slide_cut_to_the_slide_area_is_not_blank(samples):
    # "Kickoff" and "Questions": two short lines on white cover under 1% of the picture
    for start, end in [(0.0, 10.0), (52.0, 60.0)]:
        slide_area = capture(samples.video, [Stretch(start, end)])[0].image[:, 160:1120]
        assert not is_blank(slide_area)


def test_a_mouse_pointer_on_a_black_screen_is_blank():
    img = np.zeros((720, 1280, 3), np.uint8)
    cv2.fillPoly(img, [np.array([[600, 300], [600, 324], [607, 318], [612, 330], [616, 328], [611, 317], [620, 317]])],
                 (255, 255, 255))
    assert is_blank(img)


def test_text_keeps_only_the_words_it_reads_with_confidence(monkeypatch):
    # Tesseract reads drawings as junk ("Tae") with low confidence; slide text reads at 85 to 96
    data = {"text": ["Ethernet", "IEEE", "802.3", "", "Tae", "Drafted", "on"], "conf": [95, 93, 90, -1, 31, 91, 88],
            "block_num": [1, 1, 1, 1, 2, 3, 3], "par_num": [1] * 7, "line_num": [1] * 7}
    monkeypatch.setattr(pytesseract, "image_to_data", lambda *a, **kw: data)
    assert ocr_text(np.zeros((10, 10, 3), np.uint8)) == "Ethernet IEEE 802.3\nDrafted on"
