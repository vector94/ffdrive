from pathlib import Path

import pytest

from ffdrive.core.catalogue import SourceInUseError
from ffdrive.core.models import LinkedSentence, ScreenKind, Sentence, SlideSpan


def test_add_source_twice_gives_the_same_id(cat, tmp_path):
    assert cat.add_source("pdf", Path("x.pdf"), 10, "ab" * 32) == cat.add_source("pdf", Path("x.pdf"), 10, "ab" * 32)
    assert cat.find_source_by_sha256("ab" * 32) is not None and cat.find_source_by_sha256("zz" * 32) is None


def test_fingerprint_search_is_sorted_and_limited(cat, tmp_path):
    src = cat.add_source("pdf", Path("x.pdf"), 1, "a" * 64)
    near = cat.add_slide(src, 0b111, "near"); exact = cat.add_slide(src, 0, "exact"); cat.add_slide(src, 0xFFFF, "far")
    assert cat.find_slides_by_fingerprint(0, max_distance=12) == [(exact, 0), (near, 3)]


def test_use_count_counts_each_recording_once(cat, tmp_path):
    pdf = cat.add_source("pdf", Path("x.pdf"), 1, "a" * 64)
    slide = cat.add_slide(pdf, 1, "Launch plan", page_number=2); rec = cat.add_source("recording", Path("r.mp4"), 1, "r" * 64)
    cat.add_span(rec, SlideSpan(slide, ScreenKind.SLIDE, 0, 10)); cat.add_span(rec, SlideSpan(slide, ScreenKind.SLIDE, 20, 30))
    assert cat.get_slide(slide).use_count == 2
    cat.clear_recording_results(rec)
    assert cat.spans_for(rec) == [] and cat.get_slide(slide).use_count == 1


def test_sentences_and_steps(cat, tmp_path):
    rec = cat.add_source("recording", Path("r.mp4"), 1, "r" * 64)
    linked = [LinkedSentence(Sentence(1.0, 2.0, "Hello.", speaker="Anna"), None)]
    cat.save_sentences(rec, linked); cat.save_sentences(rec, linked)
    assert cat.sentences_for(rec) == linked
    cat.mark_step_done(rec, "slides")
    assert cat.step_done(rec, "slides") and not cat.step_done(rec, "speech")


def test_saving_spans_again_replaces_them(cat, tmp_path):
    pdf = cat.add_source("pdf", Path("a.pdf"), 1, "p" * 64); s1 = cat.add_slide(pdf, 1, "x", page_number=1)
    rec = cat.add_source("recording", Path("r.mp4"), 1, "r" * 64)
    spans = [SlideSpan(s1, ScreenKind.SLIDE, 0.0, 10.0), SlideSpan(s1, ScreenKind.SLIDE, 20.0, 30.0)]
    cat.save_spans(rec, spans); cat.save_spans(rec, spans)
    assert cat.spans_for(rec) == spans and cat.get_slide(s1).use_count == 2


def test_deleting_a_recording_hands_a_shared_slide_to_the_recording_that_still_uses_it(cat, tmp_path):
    first = cat.add_source("recording", Path("jan.mp4"), 1, "a" * 64); second = cat.add_source("recording", Path("feb.mp4"), 1, "b" * 64)
    shared = cat.add_slide(first, 1, "Questions", image_path=tmp_path / "7.webp")
    cat.save_spans(first, [SlideSpan(shared, ScreenKind.SLIDE, 0.0, 5.0)])
    cat.save_spans(second, [SlideSpan(shared, ScreenKind.SLIDE, 0.0, 5.0)])
    assert cat.delete_source(first) == []  # no picture to remove: the slide stays
    kept = cat.get_slide(shared)
    assert (kept.origin_source_id, kept.use_count) == (second, 1) and [s.id for s in cat.sources()] == [second]


def test_a_pdf_in_use_is_not_deleted(cat, tmp_path):
    pdf = cat.add_source("pdf", Path("a.pdf"), 1, "p" * 64); page = cat.add_slide(pdf, 1, "x", page_number=1)
    rec = cat.add_source("recording", Path("r.mp4"), 1, "r" * 64); cat.save_spans(rec, [SlideSpan(page, ScreenKind.SLIDE, 0.0, 5.0)])
    with pytest.raises(SourceInUseError):
        cat.delete_source(pdf)
    assert cat.get_slide(page).use_count == 2


def test_the_same_content_at_two_paths_is_one_source(cat):
    a = cat.add_source("pdf", Path("/t/x.pdf"), 10, "ab" * 32); b = cat.add_source("pdf", Path("/t/y.pdf"), 10, "ab" * 32)
    assert a == b and [s.id for s in cat.sources()] == [a] and cat.source_path(a) == Path("/t/x.pdf")


def test_the_package_is_remembered_and_forgotten_on_delete(cat, tmp_path):
    rec = cat.add_source("recording", Path("/t/r.mp4"), 1000, "cd" * 32)
    cat.set_package(rec, tmp_path / "r.ffdrive", 40)
    assert cat.package_of(rec) == (tmp_path / "r.ffdrive", 40)
    cat.delete_source(rec)
    assert cat.sources() == [] and cat.find_source_by_sha256("cd" * 32) is None


def test_a_changed_file_added_again_under_the_same_path_keeps_the_earlier_one(cat):
    a = cat.add_source("pdf", Path("/t/deck.pdf"), 1, "a" * 64); b = cat.add_source("pdf", Path("/t/deck.pdf"), 2, "b" * 64)
    assert a != b and [(s.id, s.path) for s in cat.sources()] == [(a, Path("/t/deck.pdf")), (b, Path("/t/deck.pdf"))]
    assert cat.source_path(a) == Path("/t/deck.pdf")
    cat.delete_source(a); cat.delete_source(b)
    assert cat.sources() == []


def test_a_content_keeps_the_name_it_was_first_added_under(cat):
    a = cat.add_source("pdf", Path("/t/x.pdf"), 1, "a" * 64); cat.add_source("pdf", Path("/t/y.pdf"), 1, "a" * 64)
    assert cat.source_path(a) == Path("/t/x.pdf")


def test_adding_for_processing_sets_the_kind_of_a_content_found_earlier(cat):
    cid = cat.connection.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, 'other', 1) RETURNING id",
                                 ("e" * 64,)).fetchone()[0]
    assert cat.add_source("pdf", Path("/t/e.pdf"), 1, "e" * 64) == cid and cat.source(cid).kind == "pdf"


def test_a_place_with_the_app_name_but_another_kind_is_refused(cat):
    cat.connection.execute("INSERT INTO places (name, kind, root) VALUES ('Added in the app', 'folder', '/x')")
    with pytest.raises(RuntimeError):
        cat.add_source("pdf", Path("/t/x.pdf"), 1, "a" * 64)


def test_the_catalogue_reports_the_size_of_its_own_tables(cat):
    assert cat.own_table_bytes() > 0
