import numpy as np
from PIL import Image

from slimstore.catalogue import Catalogue
from slimstore.fingerprint import phash_of
from slimstore.match import MatchResult, SlideCandidate, find_or_add_slide, merge_builds
from slimstore.pdfs import add_pdf
from slimstore.screen import classify
from slimstore.stretches import Stretch, capture
from slimstore.text import ocr_text, same_words


def test_same_words_tolerates_an_ocr_slip():
    assert same_words("Launch plan The launch moves to the second quarter",
                      "launch plan the launch moves to the 2econd quarter") is True


def test_different_numbers_are_never_the_same():
    assert same_words("Budget Quarter 1 budget is 120 thousand euro for the pilot team",
                      "Budget Quarter 2 budget is 150 thousand euro for the pilot team") is False


def test_too_few_words_give_no_answer():
    assert same_words("Q&A", "Questions") is None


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


def test_a_pdf_slide_is_found_and_nothing_is_saved(samples, tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); ids = add_pdf(cat, samples.pdf)
    rec = cat.add_source("recording", samples.video, 1, "r")
    img = frame_at(samples, 14.0, 24.0)
    res = find_or_add_slide(cat, rec, img, ocr_text(img), slides_dir=tmp_path / "slides")
    assert res == MatchResult(slide_id=ids[1], found=True)
    assert not (tmp_path / "slides").exists() or list((tmp_path / "slides").iterdir()) == []


def test_same_template_with_other_numbers_is_a_new_slide(samples, tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); pdf = cat.add_source("pdf", samples.pdf, 1, "p")
    q1 = frame_at(samples, 24.0, 34.0)
    cat.add_slide(pdf, phash_of(q1), ocr_text(q1), page_number=3)
    rec = cat.add_source("recording", samples.video, 1, "r")
    q2 = frame_at(samples, 34.0, 44.0)
    assert find_or_add_slide(cat, rec, q2, ocr_text(q2), slides_dir=tmp_path / "slides").found is False


def test_unknown_slide_is_saved_as_lossless_webp_and_found_next_time(samples, tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); rec = cat.add_source("recording", samples.video, 1, "r")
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
