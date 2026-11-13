"""Joining the build steps of one slide, one picture at a time and in time order."""

import cv2
import numpy as np

from drawings import picture
from ffdrive.engines.video.interface import Shown
from ffdrive.engines.video.stretches.builds import SlideCandidate, iter_merge_builds, merge_builds
from ffdrive.engines.video.stretches.stretches import Stretch


def cand(start, end, text):
    return SlideCandidate(Stretch(start, end), np.zeros((4, 4, 3), np.uint8), text)


def test_build_steps_join_the_complete_slide():
    out = merge_builds([cand(0, 5, "Plan first point"), cand(5, 9, "Plan first point second point"),
                        cand(9, 20, "Another slide entirely here")])
    assert [(c.stretch.start_s, c.stretch.end_s, c.text) for c in out] == [
        (0, 9, "Plan first point second point"), (9, 20, "Another slide entirely here")]


def test_changed_numbers_are_not_build_steps():
    a = cand(24, 34, "Budget Quarter 1 budget is 120 thousand euro for the pilot team")
    b = cand(34, 44, "Budget Quarter 2 budget is 150 thousand euro for the pilot team")
    assert merge_builds([a, b]) == [a, b]


def test_a_gap_stops_a_build():
    a, b = cand(0, 5, "plan first point"), cand(8, 12, "plan first point second point")
    assert merge_builds([a, b]) == [a, b]

def test_a_picture_with_no_text_is_never_folded_away():
    chart, next_slide = cand(0, 5, ""), cand(5, 9, "Results by region for the pilot")
    assert merge_builds([chart, next_slide]) == [chart, next_slide]

def test_a_chart_is_not_folded_into_the_slide_that_repeats_its_title():
    chart = picture("Revenue by region")
    cv2.rectangle(chart, (60, 200), (130, 340), (0, 0, 0), -1); cv2.rectangle(chart, (220, 260), (290, 340), (0, 0, 0), -1)
    a = SlideCandidate(Stretch(0, 30), chart, "Revenue by region")
    b = SlideCandidate(Stretch(30, 60), picture("Revenue by region", "Nordics up 10 percent", "Europe flat"),
                       "Revenue by region Nordics up 10 percent Europe flat")
    assert merge_builds([a, b]) == [a, b]


def test_a_build_step_drawn_on_the_same_slide_still_joins():
    a = SlideCandidate(Stretch(0, 5), picture("Plan", "first point"), "Plan first point")
    b = SlideCandidate(Stretch(5, 9), picture("Plan", "first point", "second point"), "Plan first point second point")
    assert [(c.stretch.start_s, c.stretch.end_s, c.text) for c in merge_builds([a, b])] == [(0, 9, b.text)]


def test_build_steps_are_joined_one_at_a_time():
    def candidates():
        yield cand(0, 5, "plan first point")
        yield cand(5, 9, "plan first point second point")
        yield cand(9, 20, "another slide entirely here")
        raise AssertionError("read further than needed")
    first = next(iter_merge_builds(candidates()))
    assert (first.stretch.start_s, first.stretch.end_s) == (0, 9)


def speaker(start, end):
    return Shown(start, end, "speaker", np.zeros((4, 4, 3), np.uint8))


def test_a_speaker_between_slides_comes_in_its_place_in_time():
    out = list(iter_merge_builds([cand(0, 5, "Agenda for today"), speaker(5, 9), cand(9, 20, "Results by region")]))
    assert [(type(item).__name__, round(item.stretch.start_s if isinstance(item, SlideCandidate) else item.start_s))
            for item in out] == [("SlideCandidate", 0), ("Shown", 5), ("SlideCandidate", 9)]


def test_a_speaker_after_a_slide_lets_the_slide_go_at_once():
    # so a long stretch of speaker pictures is never held in memory behind one slide
    def pictures():
        yield cand(0, 5, "Agenda for today")
        yield speaker(5, 9)
        raise AssertionError("read further than needed")
    out = iter_merge_builds(pictures())
    assert next(out).text == "Agenda for today" and next(out).kind == "speaker"
