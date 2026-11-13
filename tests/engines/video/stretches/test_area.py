import cv2
import numpy as np
import pytest

from ffdrive.engines.video.stretches.area import find_slide_area, slide_area_from_samples
from ffdrive.engines.video.stretches.stretches import find_stretches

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


def editing_view_samples():
    """PowerPoint's editing view, as in a recorded lecture: a ribbon, a thumbnail panel whose highlight moves
    and whose numbers change as it scrolls, a status bar with the slide number, and the slide itself."""
    out = []
    for i, text in enumerate(TEXTS):
        a = np.full((720, 1280, 3), 0xE6, np.uint8)
        a[:110] = 0xF8
        cv2.putText(a, "File  Home  Insert  Draw  Design", (20, 80), FONT, 0.8, (60, 60, 60), 2)
        current = i % 4
        for k in range(6):
            y = 130 + 95 * k
            a[y:y + 80, 20:127] = 255
            cv2.putText(a, str(k + 1 + i % 3), (24, y + 20), FONT, 0.5, (0, 0, 0), 1)
        cv2.rectangle(a, (16, 126 + 95 * current), (131, 214 + 95 * current), (0, 90, 230), 3)
        cv2.putText(a, f"Slide {current + 1} of 41", (20, 708), FONT, 0.6, (60, 60, 60), 1)
        a[130:670, 290:1010] = 255
        cv2.putText(a, text, (330, 260), FONT, 2, (0, 0, 0), 4)
        out.append((a, a.copy()))
    return out


def test_the_slide_is_found_inside_powerpoints_editing_view():
    area = slide_area_from_samples(editing_view_samples(), face_boxes=lambda f: [])
    assert area.box == pytest.approx((290, 130, 1010, 670), abs=8)


def test_slide_area_of_the_editing_view_sample(samples):
    assert find_slide_area(samples.editing_view).box == pytest.approx((290, 130, 1010, 670), abs=8)


def test_how_the_area_was_found_is_kept():
    framed = slide_area_from_samples(editing_view_samples(), face_boxes=lambda f: [])
    assert framed.how == "framed" and 0.25 <= framed.share <= 1  # the rectangle holds this share of the changes
    still = slide_area_from_samples(meeting_samples(["Same"] * 10, webcam=False), face_boxes=lambda f: [])
    assert still.how == "whole picture" and still.share is None


def test_changes_with_no_frame_around_them_give_their_groups():
    # a picture far wider than a slide, with nothing drawn around the text: no rectangle of a slide's proportions
    samples = []
    for text in TEXTS:
        a = np.full((400, 1600, 3), 255, np.uint8)
        cv2.putText(a, text, (500, 220), FONT, 2, (0, 0, 0), 4)
        samples.append((a, a.copy()))
    area = slide_area_from_samples(samples, face_boxes=lambda f: [])
    assert area.how == "groups" and area.share is None
