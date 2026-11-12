import hashlib

import pytest

from slimstore.catalogue import SourceInUseError
from slimstore.documents import add_document, process_document
from slimstore.library import delete_results, list_items, paged_document, recording_document
from slimstore.models import Sentence
from slimstore.pipeline import process_recording


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def say(*sentences):
    return lambda wav, model_name: [Sentence(*s) for s in sentences]


TALK = say((15.0, 18.0, "The launch moves to the second quarter."), (53.0, 55.0, "Thank you, any questions?"))


def process(cat, samples, tmp_path, recording, transcriber=TALK):
    data, out = tmp_path / "data", tmp_path / "out"
    ids = add_document(cat, samples.pdf, data_dir=data)
    rep = process_recording(recording, catalogue=cat, data_dir=data, out_dir=out, transcriber=transcriber)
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
    page = lambda n: {"file": "Roadmap.pdf", "kind": "pdf", "page": n}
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
    pages = paged_document(cat, cat.get_slide(ids[0]).origin_source_id)["pages"]
    assert [p["page"] for p in pages] == [1, 2, 3, 4] and "Kickoff" in pages[0]["text"]


def test_a_document_lists_and_reads_as_its_own_kind(cat, documents, tmp_path):
    process_document(documents.files[".xlsx"], catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    [item] = list_items(cat, tmp_path / "out")
    assert (item["name"], item["kind"], item["pages"]) == ("Budget.xlsx", "document", 1)
    doc = paged_document(cat, item["id"])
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
