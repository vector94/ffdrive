import cv2
import numpy as np
import pytest
from PIL import Image

from ffdrive.processing.fingerprint import phash_of
from ffdrive.processing.match import MatchResult, SlideCandidate, find_or_add_slide, iter_merge_builds, merge_builds
from ffdrive.processing.pdfs import add_pdf
from ffdrive.screen import classify
from ffdrive.stretches import Stretch, capture
from ffdrive.engines.ocr.tesseract.reading import ocr_text
from ffdrive.processing.words import same_words, words_in_common


def test_same_words_tolerates_an_ocr_slip():
    assert same_words("Launch plan The launch moves to the second quarter",
                      "launch plan the launch moves to the 2econd quarter") is True


def test_different_numbers_are_never_the_same():
    assert same_words("Budget Quarter 1 budget is 120 thousand euro for the pilot team",
                      "Budget Quarter 2 budget is 150 thousand euro for the pilot team") is False


def test_too_few_words_that_agree_give_no_answer():
    # The plan had "Q&A" against "Questions" give no answer; short texts that differ are now different
    # slides (see the next test), so title slides on one template are not merged by their fingerprints.
    assert same_words("Q&A", "Q & A") is None


def test_short_titles_that_differ_are_different_slides():
    assert same_words("Q&A", "Questions") is False
    assert same_words("Agenda", "Summary") is False
    assert same_words("Part 2", "Part 3") is False


def test_numbers_written_with_letters_must_agree_too():
    assert same_words("Q1 budget is 120k euro for the pilot team in Sweden and Norway this year",
                      "Q2 budget is 150k euro for the pilot team in Sweden and Norway this year") is False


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


def frame_at(samples, start, end):
    _, clean = classify(capture(samples.video, [Stretch(start, end)])[0].image)
    return clean


def test_a_pdf_slide_is_found_and_nothing_is_saved(cat, samples, tmp_path):
    ids = add_pdf(cat, samples.pdf)
    rec = cat.add_source("recording", samples.video, 1, "r" * 64)
    img = frame_at(samples, 14.0, 24.0)
    res = find_or_add_slide(cat, rec, img, ocr_text(img), slides_dir=tmp_path / "slides")
    assert res == MatchResult(slide_id=ids[1], found=True)
    assert not (tmp_path / "slides").exists() or list((tmp_path / "slides").iterdir()) == []


def test_same_template_with_other_numbers_is_a_new_slide(cat, samples, tmp_path):
    pdf = cat.add_source("pdf", samples.pdf, 1, "p" * 64)
    q1 = frame_at(samples, 24.0, 34.0)
    cat.add_slide(pdf, phash_of(q1), ocr_text(q1), page_number=3)
    rec = cat.add_source("recording", samples.video, 1, "r" * 64)
    q2 = frame_at(samples, 34.0, 44.0)
    assert find_or_add_slide(cat, rec, q2, ocr_text(q2), slides_dir=tmp_path / "slides").found is False


def test_unknown_slide_is_saved_as_lossless_webp_and_found_next_time(cat, samples, tmp_path):
    rec = cat.add_source("recording", samples.video, 1, "r" * 64)
    img = frame_at(samples, 52.0, 60.0); text = ocr_text(img)
    first = find_or_add_slide(cat, rec, img, text, slides_dir=tmp_path / "slides")
    path = cat.get_slide(first.slide_id).image_path
    assert first.found is False and path == tmp_path / "slides" / f"{first.slide_id}.webp"
    assert Image.open(path).format == "WEBP"
    second = find_or_add_slide(cat, rec, img, text, slides_dir=tmp_path / "slides")
    assert second == MatchResult(slide_id=first.slide_id, found=True)


def test_a_picture_with_no_text_is_never_folded_away():
    chart, next_slide = cand(0, 5, ""), cand(5, 9, "Results by region for the pilot")
    assert merge_builds([chart, next_slide]) == [chart, next_slide]


def picture(*lines):
    img = np.full((360, 480, 3), 255, np.uint8)
    for n, line in enumerate(lines):
        cv2.putText(img, line, (20, 50 + 50 * n), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 0), 2)
    return img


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


def test_a_slide_whose_picture_was_never_saved_gets_it_when_found_again(cat, samples, tmp_path):
    rec = cat.add_source("recording", samples.video, 1, "r" * 64)
    img = frame_at(samples, 52.0, 60.0); text = ocr_text(img)
    half_made = cat.add_slide(rec, phash_of(img), text)  # as if the run stopped before the picture was written
    res = find_or_add_slide(cat, rec, img, text, slides_dir=tmp_path / "slides")
    path = cat.get_slide(half_made).image_path
    assert res == MatchResult(slide_id=half_made, found=True) and path is not None and Image.open(path).format == "WEBP"


def test_a_number_the_reading_missed_is_no_conflict():
    full = "Ethernet IEEE 802.3 Drafted on a napkin by Robert Metcalf while at XEROX PARC early 1970 ALOHA 1968"
    assert same_words(full, full.replace("802.3", "")) is True


def test_when_the_words_waver_nearly_identical_pictures_are_the_same_slide(cat, tmp_path):
    rec = cat.add_source("recording", tmp_path / "r.mp4", 1, "r" * 64)
    table = picture("The Layer Cake", "Application  Transport", "Network  Link")
    first = find_or_add_slide(cat, rec, table, "The Layer Cake Application Transport Network Link", slides_dir=tmp_path / "s")
    pointer = table.copy(); cv2.fillPoly(pointer, [np.array([[300, 200], [300, 222], [306, 217], [318, 215]])], (0, 0, 0))
    again = find_or_add_slide(cat, rec, pointer, "The Layer Cake Telnet NTP Session", slides_dir=tmp_path / "s")
    assert again == MatchResult(slide_id=first.slide_id, found=True)


def test_nearly_identical_pictures_with_conflicting_numbers_stay_apart(cat, tmp_path):
    rec = cat.add_source("recording", tmp_path / "r.mp4", 1, "r" * 64)
    q1 = picture("Budget", "Quarter 1 budget is 120 thousand")
    first = find_or_add_slide(cat, rec, q1, "Budget Quarter 1 budget is 120 thousand", slides_dir=tmp_path / "s")
    q2 = picture("Budget", "Quarter 2 budget is 150 thousand")
    assert find_or_add_slide(cat, rec, q2, "Budget Quarter 2 budget is 150 thousand", slides_dir=tmp_path / "s").found is False


def test_each_match_says_why(cat, samples, tmp_path):
    ids = add_pdf(cat, samples.pdf)
    rec = cat.add_source("recording", samples.video, 1, "r" * 64)
    page = frame_at(samples, 14.0, 24.0)
    found = find_or_add_slide(cat, rec, page, ocr_text(page), slides_dir=tmp_path / "slides")
    assert found.slide_id == ids[1] and found.reason == "PDF page, words agree"
    assert isinstance(found.distance, int) and found.similarity >= 0.85
    extra = frame_at(samples, 52.0, 60.0); text = ocr_text(extra)
    new = find_or_add_slide(cat, rec, extra, text, slides_dir=tmp_path / "slides")
    assert new.reason == "new slide"
    again = find_or_add_slide(cat, rec, extra, text, slides_dir=tmp_path / "slides")
    assert again.reason == "seen before, words agree" and again.distance == 0 and again.similarity == 1.0


def test_a_short_title_is_matched_by_its_fingerprint_and_says_so(cat, tmp_path):
    rec = cat.add_source("recording", tmp_path / "r.mp4", 1, "r" * 64)
    title = picture("Agenda")
    find_or_add_slide(cat, rec, title, "Agenda", slides_dir=tmp_path / "s")
    again = find_or_add_slide(cat, rec, title, "Agenda", slides_dir=tmp_path / "s")
    assert again.found and again.reason == "seen before, few words, close fingerprint"


def test_wavering_words_matched_by_the_pictures_say_so(cat, tmp_path):
    rec = cat.add_source("recording", tmp_path / "r.mp4", 1, "r" * 64)
    table = picture("The Layer Cake", "Application  Transport", "Network  Link")
    find_or_add_slide(cat, rec, table, "The Layer Cake Application Transport Network Link", slides_dir=tmp_path / "s")
    again = find_or_add_slide(cat, rec, table, "The Layer Cake Telnet NTP Session", slides_dir=tmp_path / "s")
    assert again.found and again.reason == "seen before, words wavered, pictures nearly identical"
    assert again.similarity < 0.85


def test_words_in_common_is_a_share():
    assert words_in_common("Budget for the pilot team", "Budget for the pilot team") == 1.0
    assert words_in_common("Budget for the pilot team", "Launch plan for the team") == pytest.approx(0.6)
    assert words_in_common("", "Budget") is None


def test_a_new_slide_is_read_closely_once(cat, tmp_path):
    rec = cat.add_source("recording", tmp_path / "r.mp4", 1, "r" * 64)
    table = picture("The Layer Cake", "Application  Transport", "Network  Link")
    text = "The Layer Cake Application Transport Network Link"
    new = find_or_add_slide(cat, rec, table, text, slides_dir=tmp_path / "s")
    stored = cat.get_slide(new.slide_id)
    assert "Layer Cake" in stored.read_text and stored.text == text  # matching keeps the plain reading
    assert new.unread_share == stored.unread_share is not None
    assert find_or_add_slide(cat, rec, table, text, slides_dir=tmp_path / "s").unread_share is None  # read once
