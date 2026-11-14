import hashlib

import pytest

from fakes import speaking
from ffdrive.core.catalogue import SourceInUseError
from decks import make_bloated_pdf, make_pptx
from ffdrive.processing.documents import process_document
from ffdrive.processing.library import choose_items, deck_document, delete_results, list_items, recording_document
from ffdrive.core.models import ScreenKind, Sentence, SlideSpan
from ffdrive.processing.pdfs import add_pdf
from ffdrive.processing.decks import add_pptx
from ffdrive.processing.shrink_pdf import shrink_pdf
from ffdrive.processing.recordings import process_recording


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def say(*sentences):
    return lambda audio, progress: [Sentence(*s) for s in sentences]


TALK = say((15.0, 18.0, "The launch moves to the second quarter."), (53.0, 55.0, "Thank you, any questions?"))


def process(cat, samples, tmp_path, recording, speech=TALK):
    data, out = tmp_path / "data", tmp_path / "out"
    ids = add_pdf(cat, samples.pdf)
    rep = process_recording(recording, catalogue=cat, data_dir=data, out_dir=out, engines=speaking(speech))
    return cat, ids, cat.find_source_by_sha256(sha(recording)), data, out, rep


def test_the_library_lists_newest_first_with_sizes(cat, samples, tmp_path):
    cat, _, _, _, out, rep = process(cat, samples, tmp_path, samples.video)
    items = list_items(cat, out)
    assert [(i["name"], i["kind"]) for i in items] == [("Kick off.mp4", "recording"), ("Roadmap.pdf", "pdf")]
    assert (items[0]["size_before"], items[0]["size_after"]) == (rep.before_bytes, rep.after_bytes)
    assert round(items[0]["duration_s"]) == 60 and items[1]["pages"] == 4


def test_a_recording_reads_as_its_sections_in_time_order(cat, samples, tmp_path):
    cat, ids, rec, *_ = process(cat, samples, tmp_path, samples.video)
    sections = recording_document(cat, rec)["sections"]
    assert [s["start"] for s in sections] == sorted(s["start"] for s in sections)
    shown = [(round(s["start"]), s["slide"]["source"]) for s in sections if s["kind"] == "slide"]
    page = lambda n: {"pdf": "Roadmap.pdf", "page": n, "kind": "pdf"}  # noqa: E731
    assert shown == [(0, page(1)), (14, page(2)), (24, page(3)), (34, page(4)), (44, page(2)), (52, {"picture": True})]
    launch = next(s for s in sections if round(s["start"]) == 14)
    assert [x["text"] for x in launch["sentences"]] == ["The launch moves to the second quarter."]


def test_a_sentence_said_while_no_slide_shows_keeps_its_place(cat, samples, tmp_path):
    cat, _, rec, *_ = process(cat, samples, tmp_path, samples.video, say((11.0, 12.5, "Can everyone see my screen?")))
    sections = recording_document(cat, rec)["sections"]
    gap = next(s for s in sections if s["sentences"])
    assert gap["kind"] == "none" and round(gap["start"]) == 11 and sections.index(gap) == 1


def test_a_pdf_reads_page_by_page(cat, samples, tmp_path):
    cat, ids, *_ = process(cat, samples, tmp_path, samples.video)
    pages = deck_document(cat, cat.get_slide(ids[0]).origin_source_id)["pages"]
    assert [p["page"] for p in pages] == [1, 2, 3, 4] and "Kickoff" in pages[0]["text"]


def test_a_document_lists_and_reads_as_its_own_kind(cat, documents, tmp_path):
    process_document(documents.files[".xlsx"], catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    [item] = list_items(cat, tmp_path / "out")
    assert (item["name"], item["kind"], item["pages"]) == ("Budget.xlsx", "document", 1)
    doc = deck_document(cat, item["id"])
    assert doc["kind"] == "document" and "120000" in doc["pages"][0]["text"]


def test_deleting_a_document_removes_its_package_and_the_figures_no_other_file_uses(cat, documents, tmp_path):
    data, out = tmp_path / "data", tmp_path / "out"
    html, htm = (process_document(documents.files[s], catalogue=cat, data_dir=data, out_dir=out) for s in (".html", ".htm"))
    figures = data / "figures"
    [shared] = list(figures.iterdir())  # the same chart in both, kept once
    delete_results(cat, cat.find_source_by_sha256(sha(documents.files[".html"])), data_dir=data, out_dir=out)
    assert not html.package.package_dir.exists() and htm.package.package_dir.exists() and shared.exists()
    delete_results(cat, cat.find_source_by_sha256(sha(documents.files[".htm"])), data_dir=data, out_dir=out)
    assert list(figures.iterdir()) == [] and list(out.iterdir()) == [] and documents.files[".htm"].exists()


def test_deleting_a_recording_removes_its_results_but_never_the_file(cat, samples, tmp_path):
    cat, ids, rec, data, out, rep = process(cat, samples, tmp_path, samples.video)
    before = sha(samples.video)
    delete_results(cat, rec, data_dir=data, out_dir=out)
    assert [i["kind"] for i in list_items(cat, out)] == ["pdf"]
    assert not rep.package_dir.exists() and not (data / "work" / str(rec)).exists()
    assert list((data / "slides").iterdir()) == []  # its one new picture was its own
    assert cat.get_slide(ids[1]).use_count == 1 and sha(samples.video) == before


def test_a_pdf_that_a_recording_uses_cannot_be_deleted_until_the_recording_is(cat, samples, tmp_path):
    cat, ids, rec, data, out, _ = process(cat, samples, tmp_path, samples.video)
    pdf = cat.get_slide(ids[0]).origin_source_id
    with pytest.raises(SourceInUseError) as refused:
        delete_results(cat, pdf, data_dir=data, out_dir=out)
    assert refused.value.users == ["Kick off.mp4"]
    delete_results(cat, rec, data_dir=data, out_dir=out)
    delete_results(cat, pdf, data_dir=data, out_dir=out)
    assert list_items(cat, out) == [] and samples.pdf.exists()


def test_a_sentence_with_no_length_sits_under_the_slide_on_screen(cat, samples, tmp_path):
    cat, _, rec, *_ = process(cat, samples, tmp_path, samples.video, say((16.0, 16.0, "Sorry.")))
    section = next(s for s in recording_document(cat, rec)["sections"] if s["sentences"])
    assert section["kind"] == "slide" and round(section["start"]) == 14


DECK = [("Radio 4490", ["Baseband uses chip X9"], "Check thermal margin"), ("Thermal budget", ["Fan speed 40%"], "")]


def deck_shown_in_a_talk(cat, tmp_path):
    """A deck, and a recording that shows its first slide for five seconds."""
    ids = add_pptx(cat, make_pptx(tmp_path / "Radio.pptx", DECK), data_dir=tmp_path / "data")
    talk = cat.add_source("recording", tmp_path / "talk.mp4", 1000, "0" * 64)
    cat.add_span(talk, SlideSpan(ids[0], ScreenKind.SLIDE, 0.0, 5.0))
    return ids, talk


def test_a_deck_reads_slide_by_slide_with_its_speaker_notes(cat, tmp_path, no_libreoffice):
    ids = add_pptx(cat, make_pptx(tmp_path / "Radio.pptx", DECK), data_dir=tmp_path / "data")
    document = deck_document(cat, cat.get_slide(ids[0]).origin_source_id)
    assert (document["kind"], document["name"]) == ("pptx", "Radio.pptx")
    assert [(p["page"], p["notes"]) for p in document["pages"]] == [(1, "Check thermal margin"), (2, "")]
    [row] = list_items(cat, tmp_path / "out")
    assert (row["kind"], row["pages"]) == ("pptx", 2)


def test_a_recording_that_shows_a_deck_slide_names_the_deck_and_the_slide(cat, tmp_path, no_libreoffice):
    ids, talk = deck_shown_in_a_talk(cat, tmp_path)
    [section] = recording_document(cat, talk)["sections"]
    assert section["slide"]["source"] == {"pdf": "Radio.pptx", "page": 1, "kind": "pptx"}
    assert section["slide"]["notes"] == "Check thermal margin"


def test_a_deck_that_a_recording_shows_cannot_be_deleted_until_the_recording_is(cat, tmp_path, no_libreoffice):
    ids, talk = deck_shown_in_a_talk(cat, tmp_path)
    deck, data = cat.get_slide(ids[0]).origin_source_id, tmp_path / "data"
    with pytest.raises(SourceInUseError):
        delete_results(cat, deck, data_dir=data, out_dir=tmp_path / "out")
    delete_results(cat, talk, data_dir=data, out_dir=tmp_path / "out")
    delete_results(cat, deck, data_dir=data, out_dir=tmp_path / "out")
    assert list_items(cat, tmp_path / "out") == [] and list((data / "slides").iterdir()) == []
    assert (tmp_path / "Radio.pptx").exists()


def test_a_pdf_with_a_smaller_copy_lists_its_size_after_and_a_deck_has_none(cat, tmp_path, no_libreoffice):
    pdf_id = cat.get_slide(add_pdf(cat, make_bloated_pdf(tmp_path / "Bloated.pdf"))[0]).origin_source_id
    report = shrink_pdf(cat, pdf_id, tmp_path / "out")
    add_pptx(cat, make_pptx(tmp_path / "Radio.pptx", DECK), data_dir=tmp_path / "data")
    rows = {row["kind"]: row for row in list_items(cat, tmp_path / "out")}
    assert (rows["pdf"]["size_after"], rows["pptx"]["size_after"]) == (report.after_bytes, None)


def test_a_recording_with_continuous_motion_says_so_in_the_library(cat, tmp_path):
    talk = cat.add_source("recording", tmp_path / "Screen demo.mp4", 1000, "d" * 64)
    cat.set_motion_warning(talk, True)
    [row] = list_items(cat, tmp_path / "out")
    assert (row["motion_warning"], row["package_level"], row["has_audio"]) == (True, None, False)


def test_a_scanned_copys_date_wins_over_the_app_copys_of_the_same_kind(cat, tmp_path):
    import os
    from datetime import UTC, datetime

    from ffdrive.storage.scan import scan_place

    folder = tmp_path / "team"
    folder.mkdir()
    pdf = make_bloated_pdf(folder / "Notes.pdf", pages=1)
    os.utime(pdf, (1_767_225_600, 1_767_225_600))  # 2026-01-01: when it was really last changed
    scan_place(cat, folder, name="Team site")
    copy = tmp_path / "upload" / "Notes.pdf"
    copy.parent.mkdir()
    copy.write_bytes(pdf.read_bytes())  # the same file, uploaded today
    add_pdf(cat, copy)
    [row] = list_items(cat, tmp_path / "out")
    assert (row["doc_date"], row["date_source"]) == (datetime(2026, 1, 1, tzinfo=UTC), "file_mtime")


def test_a_deck_drawn_from_its_text_says_so_in_the_library(cat, tmp_path, no_libreoffice):
    add_pptx(cat, make_pptx(tmp_path / "Radio.pptx", DECK), data_dir=tmp_path / "data")
    add_pdf(cat, make_bloated_pdf(tmp_path / "Report.pdf", pages=1))
    rows = {row["kind"]: row for row in list_items(cat, tmp_path / "out")}
    assert (rows["pptx"]["drawn_from_text"], rows["pdf"]["drawn_from_text"]) == (True, False)


ROWS = [  # as the library lists them: newest first
    {"id": 4, "name": "Town hall.mp4", "kind": "recording", "size_before": 900, "size_after": 90, "duration_s": 600,
     "places": ["Ericsson Play"]},
    {"id": 3, "name": "roadmap Rev B.pdf", "kind": "pdf", "size_before": 300, "size_after": 270, "pages": 9,
     "places": ["Team site"]},
    {"id": 2, "name": "Kickoff.mp4", "kind": "recording", "size_before": 500, "size_after": None, "duration_s": None,
     "places": ["Team site"]},
    {"id": 1, "name": "Roadmap Rev A.pptx", "kind": "pptx", "size_before": 400, "size_after": None, "pages": 20,
     "places": ["Added in the app"]},
]


def ids(rows):
    return [row["id"] for row in rows]


def test_the_library_is_filtered_by_words_in_the_name_type_and_place():
    assert ids(choose_items(ROWS)) == [4, 3, 2, 1]  # nothing chosen: all, newest first
    assert ids(choose_items(ROWS, q="ROADMAP rev")) == [3, 1]  # every word, in any case
    assert ids(choose_items(ROWS, kind="recording")) == [4, 2]
    assert ids(choose_items(ROWS, place="Team site")) == [3, 2]
    assert ids(choose_items(ROWS, q="roadmap", kind="pdf", place="Team site")) == [3]
    assert choose_items(ROWS, q="no such file") == []


@pytest.mark.parametrize("sort, order, expected", [
    ("newest", "asc", [4, 3, 2, 1]),  # no column chosen: newest first, whatever the order
    ("newest", "desc", [4, 3, 2, 1]),
    ("name", "asc", [2, 1, 3, 4]),  # A to Z, whatever the case
    ("name", "desc", [4, 3, 1, 2]),
    ("kind", "asc", [3, 1, 4, 2]),  # the kinds together; within one, newest first
    ("before", "asc", [3, 1, 2, 4]),
    ("before", "desc", [4, 2, 1, 3]),
    ("after", "asc", [4, 3, 2, 1]),  # those with no smaller copy last, either way
    ("after", "desc", [3, 4, 2, 1]),
    ("saved", "asc", [3, 4, 2, 1]),  # 10% then 90% saved; none saved yet last
    ("saved", "desc", [4, 3, 2, 1]),
    ("length", "asc", [4, 3, 1, 2]),  # recordings by time, then the paged by pages; one with no length last
    ("length", "desc", [4, 1, 3, 2]),  # recordings first either way: longest, then the most pages
])
def test_the_library_is_sorted_by_a_column_either_way(sort, order, expected):
    assert ids(choose_items(ROWS, sort=sort, order=order)) == expected
