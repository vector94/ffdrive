from pathlib import Path

import pytest

from slimstore.catalogue import Catalogue, SourceInUseError
from slimstore.models import LinkedSentence, ScreenKind, Sentence, SlideSpan


def test_add_source_twice_gives_the_same_id(tmp_path):
    cat = Catalogue.open(tmp_path / "c.db")
    assert cat.add_source("pdf", Path("x.pdf"), 10, "ab") == cat.add_source("pdf", Path("x.pdf"), 10, "ab")
    assert cat.find_source_by_sha256("ab") is not None and cat.find_source_by_sha256("zz") is None


def test_fingerprint_search_is_sorted_and_limited(tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); src = cat.add_source("pdf", Path("x.pdf"), 1, "a")
    near = cat.add_slide(src, 0b111, "near"); exact = cat.add_slide(src, 0, "exact"); cat.add_slide(src, 0xFFFF, "far")
    assert cat.find_slides_by_fingerprint(0, max_distance=12) == [(exact, 0), (near, 3)]


def test_use_count_counts_each_recording_once(tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); pdf = cat.add_source("pdf", Path("x.pdf"), 1, "a")
    slide = cat.add_slide(pdf, 1, "Launch plan", page_number=2); rec = cat.add_source("recording", Path("r.mp4"), 1, "r")
    cat.add_span(rec, SlideSpan(slide, ScreenKind.SLIDE, 0, 10)); cat.add_span(rec, SlideSpan(slide, ScreenKind.SLIDE, 20, 30))
    assert cat.get_slide(slide).use_count == 2
    cat.clear_recording_results(rec)
    assert cat.spans_for(rec) == [] and cat.get_slide(slide).use_count == 1


def test_sentences_and_steps(tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); rec = cat.add_source("recording", Path("r.mp4"), 1, "r")
    linked = [LinkedSentence(Sentence(1.0, 2.0, "Hello.", speaker="Anna"), None)]
    cat.save_sentences(rec, linked); cat.save_sentences(rec, linked)
    assert cat.sentences_for(rec) == linked
    cat.mark_step_done(rec, "slides")
    assert cat.step_done(rec, "slides") and not cat.step_done(rec, "speech")


def test_saving_spans_again_replaces_them(tmp_path):
    cat = Catalogue.open(tmp_path / "c.db")
    pdf = cat.add_source("pdf", Path("a.pdf"), 1, "p"); s1 = cat.add_slide(pdf, 1, "x", page_number=1)
    rec = cat.add_source("recording", Path("r.mp4"), 1, "r")
    spans = [SlideSpan(s1, ScreenKind.SLIDE, 0.0, 10.0), SlideSpan(s1, ScreenKind.SLIDE, 20.0, 30.0)]
    cat.save_spans(rec, spans); cat.save_spans(rec, spans)
    assert cat.spans_for(rec) == spans and cat.get_slide(s1).use_count == 2


def test_deleting_a_recording_hands_a_shared_slide_to_the_recording_that_still_uses_it(tmp_path):
    cat = Catalogue.open(tmp_path / "c.db")
    first = cat.add_source("recording", Path("jan.mp4"), 1, "a"); second = cat.add_source("recording", Path("feb.mp4"), 1, "b")
    shared = cat.add_slide(first, 1, "Questions", image_path=tmp_path / "7.webp")
    cat.save_spans(first, [SlideSpan(shared, ScreenKind.SLIDE, 0.0, 5.0)])
    cat.save_spans(second, [SlideSpan(shared, ScreenKind.SLIDE, 0.0, 5.0)])
    assert cat.delete_source(first) == []  # no picture to remove: the slide stays
    kept = cat.get_slide(shared)
    assert (kept.origin_source_id, kept.use_count) == (second, 1) and [s.id for s in cat.sources()] == [second]


def test_a_pdf_in_use_is_not_deleted(tmp_path):
    cat = Catalogue.open(tmp_path / "c.db")
    pdf = cat.add_source("pdf", Path("a.pdf"), 1, "p"); page = cat.add_slide(pdf, 1, "x", page_number=1)
    rec = cat.add_source("recording", Path("r.mp4"), 1, "r"); cat.save_spans(rec, [SlideSpan(page, ScreenKind.SLIDE, 0.0, 5.0)])
    with pytest.raises(SourceInUseError):
        cat.delete_source(pdf)
    assert cat.get_slide(page).use_count == 2
