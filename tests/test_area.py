import cv2
import numpy as np
import pytest

from slimstore.area import find_slide_area, slide_area_from_samples
from slimstore.stretches import find_stretches

FONT = cv2.FONT_HERSHEY_SIMPLEX
TEXTS = ["Kickoff", "Launch plan", "Budget Q1", "Budget Q2", "Questions"] * 6


def meeting_samples(texts, *, webcam=True, slide=(160, 100, 880, 640)):
    rng = np.random.default_rng(0); out = []
    x0, y0, x1, y1 = slide
    for text in texts:
        a = np.full((720, 1280, 3), 0x20, np.uint8); a[:60] = 0x40; a[y0:y1, x0:x1] = 255
        cv2.putText(a, text, (x0 + 40, y0 + 200), FONT, 2, (0, 0, 0), 4)
        b = a.copy()
        if webcam:
            for f in (a, b):
                f[510:690, 1010:1250] = rng.integers(0, 255, (180, 240, 3), dtype=np.uint8)
        out.append((a, b))
    return out


def test_the_slide_is_found_and_the_webcam_left_out():
    area = slide_area_from_samples(meeting_samples(TEXTS), face_boxes=lambda f: [])
    assert area.box == pytest.approx((160, 100, 880, 640), abs=8)


def test_a_webcam_inside_a_full_screen_slide_is_ignored():
    area = slide_area_from_samples(meeting_samples(TEXTS, slide=(0, 0, 1280, 720)), face_boxes=lambda f: [])
    assert area.box == (0, 0, 1280, 720)
    assert area.ignore[600, 1100] and not area.ignore[300, 400]


def test_a_still_face_that_keeps_appearing_is_ignored():
    samples = meeting_samples(TEXTS, webcam=False, slide=(0, 0, 1280, 720))
    area = slide_area_from_samples(samples, face_boxes=lambda f: [(1010, 510, 240, 180)])
    assert area.ignore is not None and area.ignore[600, 1100]


def test_nothing_changing_gives_the_whole_picture():
    area = slide_area_from_samples(meeting_samples(["Same"] * 10, webcam=False), face_boxes=lambda f: [])
    assert area.box == (0, 0, 1280, 720) and area.ignore is None


def test_slide_area_of_the_meeting_sample(samples):
    assert find_slide_area(samples.meeting).box == pytest.approx((160, 100, 880, 640), abs=16)


def test_slide_area_of_the_plain_sample(samples):
    assert find_slide_area(samples.video).box == pytest.approx((160, 0, 1120, 720), abs=16)


def test_slide_area_of_a_deck_with_no_blank_screen(samples):
    # titles and body texts change as separate groups; the box must still hold the whole slide
    assert find_slide_area(samples.no_blank).box == pytest.approx((160, 0, 1120, 720), abs=16)


def test_fades_between_slides_are_not_live_video(samples):
    area = find_slide_area(samples.faded)
    assert area.ignore is None and len(find_stretches(samples.faded, area=area)) == 4


def test_finding_the_slide_area_reports_each_point(samples):
    seen = []
    find_slide_area(samples.video, progress=seen.append)
    assert len(seen) == 30 and seen[-1] == 1.0
