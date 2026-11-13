import cv2
import numpy as np
import pytest
from PIL import Image

from ffdrive.processing.fingerprint import phash_of
from ffdrive.processing.match import MatchResult, find_or_add_slide
from ffdrive.processing.pdfs import add_pdf
from ffdrive.engines.video.stretches.screen import classify
from ffdrive.engines.video.stretches.stretches import Stretch, capture
from ffdrive.engines.ocr.tesseract.reading import ocr_text
from ffdrive.core.words import same_words, words_in_common
from drawings import picture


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


def frame_at(samples, start, end):
    _, clean = classify(capture(samples.video, [Stretch(start, end)])[0].image, ocr=ocr_text)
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


def _rich_diagram_slide(title: str, metric_line: str) -> np.ndarray:
    img = np.full((540, 960, 3), 248, np.uint8)
    cv2.rectangle(img, (30, 25), (930, 95), (25, 55, 120), -1)
    cv2.putText(img, title, (50, 72), cv2.FONT_HERSHEY_SIMPLEX, 1.15, (255, 255, 255), 3)
    cv2.putText(img, metric_line, (50, 145), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (20, 20, 20), 2)
    # Rich diagram boxes, grid nodes and arrows so local keypoints span the slide body.
    for idx, label in enumerate(("Edge Gateway", "Orchestrator", "Policy Engine", "Telemetry Bus")):
        x0 = 55 + idx * 215
        cv2.rectangle(img, (x0, 200), (x0 + 185, 340), (40, 90, 160), 3)
        cv2.putText(img, label, (x0 + 12, 265), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (15, 15, 15), 2)
        cv2.circle(img, (x0 + 92, 305), 18, (60, 130, 90), 2)
        if idx < 3:
            cv2.arrowedLine(img, (x0 + 185, 270), (x0 + 215, 270), (30, 30, 30), 3)
    cv2.putText(
        img,
        "Zero touch provisioning across hybrid branches with deterministic failover",
        (50, 430),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.68,
        (30, 30, 30),
        2,
    )
    return img


def test_slide_inside_teams_window_chrome_matches_catalogue_slide_via_geometry_and_words(cat, tmp_path):
    deck_src = cat.add_source("pptx", tmp_path / "deck.pptx", 1, "d" * 64)
    rec = cat.add_source("recording", tmp_path / "teams.mp4", 1, "r" * 64)
    clean_slide = _rich_diagram_slide("SD WAN Architecture", "Branch rollout across 42 sites")
    slide_text = (
        "SD WAN Architecture Branch rollout across 42 sites Edge Gateway Orchestrator Policy Engine "
        "Telemetry Bus Zero touch provisioning across hybrid branches with deterministic failover"
    )
    slide_path = tmp_path / "slides" / "deck1.webp"
    slide_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(slide_path), clean_slide)
    deck_slide_id = cat.add_slide(deck_src, phash_of(clean_slide), slide_text, page_number=1, image_path=slide_path)

    # Frame the slide inside dark Teams chrome (top control bar + right speaker rail), shifting global pHash > 12 bits.
    framed = np.full((720, 1280, 3), 28, np.uint8)
    cv2.rectangle(framed, (0, 0), (1280, 58), (20, 20, 24), -1)
    cv2.putText(framed, "01:14:22  |  People  Chat  Reactions  Leave", (680, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (220, 220, 220), 2)
    scaled = cv2.resize(clean_slide, (880, 495), interpolation=cv2.INTER_AREA)
    framed[95 : 95 + 495, 40 : 40 + 880] = scaled
    cv2.rectangle(framed, (960, 95), (1240, 290), (55, 65, 85), -1)
    cv2.circle(framed, (1100, 192), 46, (180, 160, 140), -1)

    assert (phash_of(framed) ^ phash_of(clean_slide)).bit_count() > 12
    framed_ocr = slide_text + " People Chat Reactions Leave Recording in progress"
    matched = find_or_add_slide(cat, rec, framed, framed_ocr, slides_dir=tmp_path / "slides")
    assert matched == MatchResult(slide_id=deck_slide_id, found=True)


def test_slide_with_live_red_presenter_ink_matches_without_merging_conflicting_numbers(cat, tmp_path):
    deck_src = cat.add_source("pptx", tmp_path / "deck.pptx", 1, "e" * 64)
    rec = cat.add_source("recording", tmp_path / "talk.mp4", 1, "f" * 64)
    clean_slide = _rich_diagram_slide("Quarter 1 Network KPI", "Throughput target 120 Gbps")
    slide_text = (
        "Quarter 1 Network KPI Throughput target 120 Gbps Edge Gateway Orchestrator Policy Engine "
        "Telemetry Bus Zero touch provisioning across hybrid branches with deterministic failover"
    )
    slide_path = tmp_path / "slides" / "kpi.webp"
    slide_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(slide_path), clean_slide)
    deck_slide_id = cat.add_slide(deck_src, phash_of(clean_slide), slide_text, page_number=2, image_path=slide_path)

    # Draw thick red presenter ink circles/underlines over > 2% of pixels and simulate partial OCR dropout.
    inked = clean_slide.copy()
    cv2.ellipse(inked, (380, 270), (150, 85), 0, 0, 360, (0, 0, 235), 9)
    cv2.line(inked, (50, 160), (560, 160), (0, 0, 235), 8)
    cv2.arrowedLine(inked, (720, 410), (530, 320), (0, 0, 235), 8)
    partial_ocr = "Quarter 1 Network KPI Throughput target 120 Gbps Edge Gateway Policy Engine deterministic failover"

    matched = find_or_add_slide(cat, rec, inked, partial_ocr, slides_dir=tmp_path / "slides")
    assert matched == MatchResult(slide_id=deck_slide_id, found=True)

    # Conflicting numbers on the same visual layout must still be kept separate!
    other_kpi = _rich_diagram_slide("Quarter 2 Network KPI", "Throughput target 150 Gbps")
    other_text = slide_text.replace("Quarter 1", "Quarter 2").replace("120", "150")
    different = find_or_add_slide(cat, rec, other_kpi, other_text, slides_dir=tmp_path / "slides")
    assert different.found is False
