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


def test_a_windowed_or_scaled_slide_matches_its_pdf_page_via_homography_without_merging_other_numbers(cat, samples,
                                                                                                       tmp_path):
    ids = add_pdf(cat, samples.pdf)
    rec = cat.add_source("recording", samples.video, 1, "r" * 64)
    page2 = frame_at(samples, 14.0, 24.0)  # Launch plan
    win = np.full((720, 1280, 3), 38, dtype=np.uint8)
    cv2.putText(win, "Browser Window - 14:32 - Tab (3)", (24, 42), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (220, 220, 220), 2)
    scaled = cv2.resize(page2, (760, 428), interpolation=cv2.INTER_AREA)
    win[120:548, 240:1000] = scaled
    found = find_or_add_slide(cat, rec, win, ocr_text(win), slides_dir=tmp_path / "slides", data_dir=tmp_path / "data")
    assert found == MatchResult(slide_id=ids[1], found=True)
    assert not (tmp_path / "slides").exists() or list((tmp_path / "slides").iterdir()) == []

    # Mirror-flipped (orientation-reversing) homography must be rejected even if local features look symmetric
    mirrored = np.full((720, 1280, 3), 38, dtype=np.uint8)
    mirrored[120:548, 240:1000] = cv2.flip(scaled, 1)
    assert find_or_add_slide(cat, rec, mirrored, ocr_text(win), slides_dir=tmp_path / "s_mirror",
                             data_dir=tmp_path / "data").found is False

    # Same template inside a window, but only Q1 is in the catalogue while the window shows Q2: must stay a new slide
    cat.delete_source(cat.get_slide(ids[0]).origin_source_id)
    cat2_pdf = cat.add_source("pdf", tmp_path / "only_q1.pdf", 1, "q" * 64)
    q1 = frame_at(samples, 24.0, 34.0)
    q1_path = tmp_path / "q1.png"; cv2.imwrite(str(q1_path), q1)
    cat.add_slide(cat2_pdf, phash_of(q1), ocr_text(q1), page_number=1, image_path=q1_path)
    q2 = frame_at(samples, 34.0, 44.0)
    win_q2 = np.full((720, 1280, 3), 38, dtype=np.uint8)
    win_q2[120:548, 240:1000] = cv2.resize(q2, (760, 428), interpolation=cv2.INTER_AREA)
    assert find_or_add_slide(cat, rec, win_q2, ocr_text(win_q2), slides_dir=tmp_path / "slides",
                             data_dir=tmp_path / "data").found is False


def test_shifted_crop_diagram_with_corner_page_number_matches_exact_build_page_not_later_step(cat, tmp_path):
    pdf_src = cat.add_source("pdf", tmp_path / "talk.pdf", 1, "d" * 64)
    rec = cat.add_source("recording", tmp_path / "talk.mp4", 1, "e" * 64)

    # Page 12 & Page 13: progressive diagram pages with standalone corner page numbers + raster chart labels
    p12 = picture("Replication Phase", "Leader replicates metadata across follower nodes", "Throughput 50 ops")
    cv2.rectangle(p12, (80, 340), (360, 470), (40, 80, 160), 2)
    cv2.putText(p12, "99th latency 24 us", (98, 415), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (20, 20, 20), 2)
    cv2.putText(p12, "12", (910, 520), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (90, 90, 90), 1)

    p13 = p12.copy()
    cv2.rectangle(p13, (895, 495), (945, 530), (255, 255, 255), -1)
    cv2.putText(p13, "13", (910, 520), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (90, 90, 90), 1)
    cv2.rectangle(p13, (420, 360), (540, 430), (160, 50, 50), 2)

    p12_path = tmp_path / "p12.png"
    p13_path = tmp_path / "p13.png"
    cv2.imwrite(str(p12_path), p12)
    cv2.imwrite(str(p13_path), p13)

    # Simulate PDF vector text layer: includes corner page number + diagram token 't1', omits raster chart numbers
    id12 = cat.add_slide(pdf_src, phash_of(p12),
                         "Replication Phase\n12\nt1\nLeader replicates metadata across follower nodes",
                         page_number=12, image_path=p12_path)
    id13 = cat.add_slide(pdf_src, phash_of(p13),
                         "Replication Phase\n13\nt1\nLeader replicates metadata across follower nodes",
                         page_number=13, image_path=p13_path)

    # Simulate OBS 8px left-edge crop of Page 12 resized to 1018x576
    obs_crop_12 = cv2.resize(p12[:, 8:], (1018, 576), interpolation=cv2.INTER_LINEAR)
    res12 = find_or_add_slide(cat, rec, obs_crop_12, ocr_text(obs_crop_12),
                              slides_dir=tmp_path / "slides", data_dir=tmp_path / "data")
    assert res12 == MatchResult(slide_id=id12, found=True)

    obs_crop_13 = cv2.resize(p13[:, 8:], (1018, 576), interpolation=cv2.INTER_LINEAR)
    res13 = find_or_add_slide(cat, rec, obs_crop_13, ocr_text(obs_crop_13),
                              slides_dir=tmp_path / "slides", data_dir=tmp_path / "data")
    assert res13 == MatchResult(slide_id=id13, found=True)

    # Changing a body number ("50 ops" -> "80 ops") with the same 8px OBS crop must never match Page 12 or 13
    p_other = picture("Replication Phase", "Leader replicates metadata across follower nodes", "Throughput 80 ops")
    cv2.rectangle(p_other, (80, 340), (360, 470), (40, 80, 160), 2)
    obs_other = cv2.resize(p_other[:, 8:], (1018, 576), interpolation=cv2.INTER_LINEAR)
    assert find_or_add_slide(cat, rec, obs_other, ocr_text(obs_other),
                             slides_dir=tmp_path / "slides", data_dir=tmp_path / "data").found is False


def test_spotlighted_cards_and_zoomed_out_overviews_stay_distinct_in_recordings(cat, tmp_path):
    rec = cat.add_source("recording", tmp_path / "explainer.mp4", 1, "f" * 64)
    slides_dir = tmp_path / "slides"

    # 1. Visual deixis: 4 identical-text pillar cards highlighted one by one must stay 4 distinct slides
    titles = ("TRACING", "TESTING", "EXPERIMENTS", "MONITORING")
    colors = ((220, 200, 35), (210, 55, 175), (30, 145, 235), (120, 215, 45))

    def render_spotlight(active_idx: int) -> np.ndarray:
        canvas = np.full((360, 640, 3), (18, 12, 10), dtype=np.uint8)
        cv2.putText(canvas, "OBSERVABILITY LAYER", (190, 46), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (210, 210, 215), 2)
        for idx, (title, bgr) in enumerate(zip(titles, colors)):
            x0 = 20 + idx * 154
            x1 = x0 + 142
            if idx == active_idx:
                cv2.rectangle(canvas, (x0, 82), (x1, 318), tuple(int(c * 0.28) for c in bgr), -1)
                cv2.rectangle(canvas, (x0, 82), (x1, 318), bgr, 3)
                txt_col = (240, 240, 245)
            else:
                cv2.rectangle(canvas, (x0, 82), (x1, 318), (42, 38, 48), 1)
                txt_col = (118, 114, 126)
            cv2.putText(canvas, title, (x0 + 10, 134), cv2.FONT_HERSHEY_SIMPLEX, 0.48, txt_col, 1)
            cv2.putText(canvas, "Step trace", (x0 + 10, 192), cv2.FONT_HERSHEY_SIMPLEX, 0.44, txt_col, 1)
            cv2.putText(canvas, "Token metrics", (x0 + 10, 238), cv2.FONT_HERSHEY_SIMPLEX, 0.44, txt_col, 1)
        return canvas

    shared_text = "OBSERVABILITY LAYER TRACING TESTING EXPERIMENTS MONITORING Step trace Token metrics"
    card_ids = []
    for k in range(4):
        res = find_or_add_slide(cat, rec, render_spotlight(k), shared_text, slides_dir=slides_dir, data_dir=tmp_path)
        assert res.found is False
        card_ids.append(res.slide_id)
    assert len(set(card_ids)) == 4

    # Returning to Card 2 with a tiny pointer dot still matches Card 2
    card2_ptr = render_spotlight(1)
    cv2.circle(card2_ptr, (240, 260), 4, (255, 255, 255), -1)
    again = find_or_add_slide(cat, rec, card2_ptr, shared_text, slides_dir=slides_dir, data_dir=tmp_path)
    assert again == MatchResult(slide_id=card_ids[1], found=True)

    # 2. A zoomed-out full diagram must not collapse into an earlier partial/zoomed-in sub-crop of the same scene
    full = np.full((540, 960, 3), (18, 14, 12), dtype=np.uint8)
    cv2.putText(full, "THE HONEST TAKE", (48, 72), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (235, 235, 240), 3)
    for idx, heading in enumerate(("HEAVY ABSTRACTIONS", "API CHURN", "BLACK BOX PIPELINES")):
        x0 = 48 + idx * 296
        cv2.rectangle(full, (x0, 110), (x0 + 272, 285), (75, 70, 90), 2)
        cv2.putText(full, heading, (x0 + 14, 156), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (220, 180, 90), 2)
        cv2.putText(full, "Production framework overhead", (x0 + 14, 212), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (185, 185, 195), 1)
        cv2.putText(full, "Refactoring across releases", (x0 + 14, 252), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (185, 185, 195), 1)
    cv2.rectangle(full, (48, 325), (912, 495), (55, 120, 95), 2)
    cv2.putText(full, "SIMPLE TASK? SKIP IT. COMPLEX AGENT? THIS IS YOUR STACK.",
                (76, 420), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (140, 235, 195), 2)

    subcrop = cv2.resize(full[18:342, 360:936], (960, 540), interpolation=cv2.INTER_LINEAR)
    r_sub = find_or_add_slide(cat, rec, subcrop, ocr_text(subcrop), slides_dir=slides_dir, data_dir=tmp_path)
    r_full = find_or_add_slide(cat, rec, full, ocr_text(full), slides_dir=slides_dir, data_dir=tmp_path)
    assert r_sub.found is False and r_full.found is False and r_full.slide_id != r_sub.slide_id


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
