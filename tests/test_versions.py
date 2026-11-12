import threading
import time

import pytest

from conftest import place_with
from decks import make_deck, make_pdf_with_meta, make_pptx
from slimstore.inventory import Inventory
from slimstore.models import ScreenKind, Sentence, SlideSpan
from slimstore.pdfs import add_pdf
from slimstore.pipeline import process_recording
from slimstore.pptx import add_pptx
from slimstore.probe import sha256_of
from slimstore.savings import savings_report
from slimstore.scan import scan_place
from slimstore.catalogue import Catalogue
from slimstore.versions import diff_versions, normalized_stem, rebuild_version_links, related_to, revision_sort_key


def add_pdf_doc(cat, path):
    return cat.get_slide(add_pdf(cat, path)[0]).origin_source_id


def links(cat):
    return sorted(cat.connection.execute("SELECT newer_id, older_id FROM content_versions").fetchall())


REV_B = ["Title: Radio 4490", "Baseband: Radio 4490 uses chip X9 at 120W", "Legacy appendix"]
REV_C = ["Title: Radio 4490", "New thermal overview slide", "Baseband: Radio 4490 uses chip X10 at 115W"]


# --- which files are versions of one document, and in what order -----------------------------------------------------

@pytest.mark.parametrize("ordered", [["A", "B", "C", "Z", "AA"], ["1", "1.1", "2", "10"], ["R1A", "R1B", "R2A"],
                                     ["PA1", "PA2", "A", "PB1", "B"]])
def test_revisions_sort_in_their_own_order(ordered):
    keys = [revision_sort_key(rev) for rev in ordered]
    assert None not in keys and keys == sorted(keys) and len(set(keys)) == len(keys)


@pytest.mark.parametrize("rev", [None, "", "final", "draft2"])
def test_an_unknown_revision_gives_no_order(rev):
    assert revision_sort_key(rev) is None


@pytest.mark.parametrize("name, stem", [
    ("Architecture Rev B.pdf", "architecture"), ("Architecture_rev_C (1).pdf", "architecture"),
    ("Copy of Architecture R1A.pptx", "architecture"), ("Architecture - Copy.pdf", "architecture"),
    ("spec_v2.pdf", "spec"), ("Roadmap 2026-01-20.pdf", "roadmap 2026 01 20")])
def test_names_are_compared_without_revision_and_copy_marks(name, stem):
    assert normalized_stem(name) == stem


def test_revisions_link_in_order_and_pair_reordered_changed_slides(cat, tmp_path):   # Review Focus 3
    id_b = add_pdf_doc(cat, make_deck(tmp_path / "Architecture Rev B.pdf", REV_B))
    id_c = add_pdf_doc(cat, make_deck(tmp_path / "Architecture Rev C.pdf", REV_C))
    scan_place(cat, tmp_path, name="RAN site", kind="shared_site")
    assert [v.content_id for v in related_to(cat, id_b).newer_versions] == [id_c]
    assert [v.content_id for v in related_to(cat, id_c).older_versions] == [id_b]
    diff = diff_versions(cat, id_b, id_c)
    assert [(d.change, d.older_page, d.newer_page) for d in diff] == [
        ("unchanged", 1, 1), ("added", None, 2), ("changed", 2, 3), ("removed", 3, None)]
    changed = diff[2].word_tokens
    assert ("removed", "X9", True) in changed and ("added", "X10", True) in changed
    assert ("removed", "120W", True) in changed and ("same", "Baseband:", False) in changed


def test_revisions_added_in_the_app_link_by_name_without_a_scan(cat, tmp_path):
    a, c, b = (add_pdf_doc(cat, make_deck(tmp_path / f"Spec rev {rev}.pdf", [f"Spec {rev} body text"]))
               for rev in ("A", "C", "B"))
    assert links(cat) == sorted([(b, a), (c, b)])


def test_scanned_files_link_by_name_even_when_never_added(cat, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    for n in (1, 2, 3):
        make_pdf_with_meta(folder / f"Plan rev {n}.pdf", pages=(f"Plan {n}",))
    scan_place(cat, folder, name="Docs")
    ids = {f.path.name: f.content_id for f in Inventory(cat).files()}
    assert links(cat) == sorted([(ids["Plan rev 2.pdf"], ids["Plan rev 1.pdf"]),
                                 (ids["Plan rev 3.pdf"], ids["Plan rev 2.pdf"])])


def test_files_without_revisions_or_with_generic_names_are_not_linked(cat, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    for name, text in [("Roadmap.pdf", "one"), ("Roadmap (1).pdf", "two"), ("Slides v1.pdf", "three"),
                       ("Slides v2.pdf", "four"), ("Notes 2026-01-20.pdf", "five"), ("Notes 2026-02-10.pdf", "six")]:
        make_pdf_with_meta(folder / name, pages=(text,))
    scan_place(cat, folder, name="Docs")
    assert links(cat) == []


def test_a_document_number_links_revisions_whatever_their_names(cat, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    make_pdf_with_meta(folder / "Intro R1A.pdf", subject="1/155 19-FGC 101 0490", pages=("a",))
    make_pdf_with_meta(folder / "Overview R1B.pdf", subject="1/155 19-FGC 101 0490 Uen", pages=("b",))
    make_pdf_with_meta(folder / "Intro R2A.pdf", subject="2/155 19-FGC 101 0490", pages=("c",))  # another document
    scan_place(cat, folder, name="Docs")
    ids = {f.path.name: f.content_id for f in Inventory(cat).files()}
    assert links(cat) == [(ids["Overview R1B.pdf"], ids["Intro R1A.pdf"])]


def test_forgetting_a_place_forgets_the_links_only_its_files_made(cat, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    for n in (1, 2):
        make_pdf_with_meta(folder / f"Plan rev {n}.pdf", pages=(f"Plan {n}",))
    scan_place(cat, folder, name="Docs")
    assert len(links(cat)) == 1
    Inventory(cat).forget_place("Docs")
    assert links(cat) == []


# --- what changed between two versions, slide by slide ----------------------------------------------------------------

def test_a_version_with_one_slide_more_pairs_the_rest_unchanged(cat, tmp_path):
    old = add_pdf_doc(cat, make_deck(tmp_path / "Arch rev A.pdf", REV_B))
    new = add_pdf_doc(cat, make_deck(tmp_path / "Arch rev B.pdf", REV_B + ["Questions and answers"]))
    assert [(d.change, d.older_page, d.newer_page) for d in diff_versions(cat, old, new)] == [
        ("unchanged", 1, 1), ("unchanged", 2, 2), ("unchanged", 3, 3), ("added", None, 4)]


def test_two_different_slides_with_few_words_are_never_paired_by_their_look_alone(cat, tmp_path):
    old = add_pdf_doc(cat, make_deck(tmp_path / "Arch rev A.pdf", ["Legacy appendix"]))
    new = add_pdf_doc(cat, make_deck(tmp_path / "Arch rev B.pdf", ["New thermal overview slide"]))
    assert [d.change for d in diff_versions(cat, old, new)] == ["removed", "added"]  # it followed no slide


def test_versions_of_a_powerpoint_deck_pair_their_slides(cat, tmp_path, no_libreoffice):
    data = tmp_path / "data"
    old = cat.get_slide(add_pptx(cat, make_pptx(tmp_path / "Radio rev A.pptx", [
        ("Radio 4490", ["Chip X9", "Output 120 W"], ""), ("Thermal", ["Fan speed 40%"], "")]), data_dir=data)[0])
    new = cat.get_slide(add_pptx(cat, make_pptx(tmp_path / "Radio rev B.pptx", [
        ("Radio 4490", ["Chip X10", "Output 120 W"], ""), ("Thermal", ["Fan speed 40%"], "")]), data_dir=data)[0])
    assert links(cat) == [(new.origin_source_id, old.origin_source_id)]
    diff = diff_versions(cat, old.origin_source_id, new.origin_source_id)
    assert [(d.change, d.older_page, d.newer_page) for d in diff] == [("changed", 1, 1), ("unchanged", 2, 2)]


# --- what else is related to a file -----------------------------------------------------------------------------------

def say(wav, model_name):
    return [Sentence(15.0, 18.0, "The launch moves to the second quarter.")]


def test_related_connects_copies_decks_and_recordings(cat, samples, tmp_path):
    pdf_id = add_pdf_doc(cat, samples.pdf)
    process_recording(samples.video, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                      transcriber=say)
    scan_place(cat, place_with(tmp_path / "team", samples.pdf, samples.video), name="Team site", kind="shared_site")
    scan_place(cat, place_with(tmp_path / "me", samples.pdf_copy), name="My drive", kind="personal_drive")
    rec_id = cat.find_source_by_sha256(sha256_of(samples.video))
    deck = related_to(cat, pdf_id)
    assert sorted((c.place_name, c.path.name) for c in deck.copies) == [("My drive", "Roadmap (1).pdf"),
                                                                        ("Team site", "Roadmap.pdf")]
    [shown] = deck.recordings_showing
    assert (shown.content_id, shown.name, round(shown.first_start_s), shown.slides) == (rec_id, "Kick off.mp4", 0, 4)
    talk = related_to(cat, rec_id)
    [shown_deck] = talk.decks_shown
    assert (shown_deck.content_id, shown_deck.name, shown_deck.slides) == (pdf_id, "Roadmap.pdf", 4)
    assert [c.place_name for c in talk.copies] == ["Team site"] and talk.recordings_showing == []


def test_related_lists_other_documents_that_share_a_slide(cat, tmp_path):
    arch = add_pdf_doc(cat, make_deck(tmp_path / "Architecture.pdf", REV_B[:2]))
    sales = add_pdf_doc(cat, make_deck(tmp_path / "Sales deck.pdf", ["Pricing for operators in 2027", REV_B[1]]))
    add_pdf_doc(cat, make_deck(tmp_path / "Other.pdf", ["Nothing in common here at all"]))
    [shared] = related_to(cat, sales).shared_slides
    assert (shared.content_id, shared.name, shared.kind, shared.slides) == (arch, "Architecture.pdf", "pdf", 1)


def test_slides_shown_in_several_files_are_reported_kept_once_without_changing_the_total(cat, tmp_path):
    folder = tmp_path / "talks"
    folder.mkdir()
    talk = folder / "talk.mp4"
    talk.write_bytes(b"x" * 5000)
    scan_place(cat, folder, name="Recordings", kind="recording_platform")
    rec = cat.add_source("recording", talk, 5000, sha256_of(talk))  # the content the scan found
    picture = tmp_path / "data" / "slides" / "1.webp"
    picture.parent.mkdir(parents=True)
    picture.write_bytes(b"p" * 1000)
    slide = cat.add_slide(rec, 0, "Radio 4490 overview", image_path=picture)
    for n in (1, 2):
        other = cat.add_source("recording", tmp_path / f"other {n}.mp4", 10, str(n) * 64)
        cat.add_span(other, SlideSpan(slide, ScreenKind.SLIDE, 0.0, 5.0))
    report = savings_report(cat, tmp_path / "data")
    assert report.by_cause["repeated slides"] == 2000  # two more showings of one 1000-byte picture, kept once
    assert report.saved_bytes == report.before_bytes - report.after_bytes
    assert report.by_cause["duplicates"] + report.by_cause["smaller versions"] == 0


# --- corporate templates: footers, classification lines and page numbers are not what a slide says --------------------

FOOTER = "Ericsson Internal | Page {n} | 1/155 19-FGC 101 0490 Uen | 2026-03-15"
TALKS = ["Title: Radio 4490 overview", "Baseband: Radio 4490 uses chip X9 at 120W",
         "Thermal design keeps the fan at 40 percent", "Roadmap for the second quarter"]


def test_a_slide_inserted_at_the_front_leaves_the_rest_unchanged_despite_numbered_footers(cat, tmp_path):
    old = add_pdf_doc(cat, make_deck(tmp_path / "Arch rev A.pdf", TALKS, FOOTER))
    new = add_pdf_doc(cat, make_deck(tmp_path / "Arch rev B.pdf", ["Agenda for the design review"] + TALKS, FOOTER))
    diff = diff_versions(cat, old, new)
    assert [(d.change, d.older_page, d.newer_page) for d in diff] == [
        ("added", None, 1), ("unchanged", 1, 2), ("unchanged", 2, 3), ("unchanged", 3, 4), ("unchanged", 4, 5)]
    assert not [token for d in diff for token in d.word_tokens if token[0] != "same" and d.change != "added"]


def test_a_shared_template_footer_never_pairs_two_different_slides(cat, tmp_path):
    id_b = add_pdf_doc(cat, make_deck(tmp_path / "Architecture Rev B.pdf", REV_B, FOOTER))
    id_c = add_pdf_doc(cat, make_deck(tmp_path / "Architecture Rev C.pdf", REV_C, FOOTER))
    diff = diff_versions(cat, id_b, id_c)
    assert [(d.change, d.older_page, d.newer_page) for d in diff] == [
        ("unchanged", 1, 1), ("added", None, 2), ("changed", 2, 3), ("removed", 3, None)]
    changed = diff[2].word_tokens
    assert ("removed", "X9", True) in changed and not [t for t in changed if t[1] in ("2", "3")]


def test_a_slide_reused_at_another_place_in_another_deck_is_shared_despite_page_numbers(cat, tmp_path):
    arch = add_pdf_doc(cat, make_deck(tmp_path / "Architecture.pdf", TALKS, FOOTER))
    sales = add_pdf_doc(cat, make_deck(tmp_path / "Sales deck.pdf", [
        "Pricing for operators in 2027", "Support contracts and terms", TALKS[1]], FOOTER))
    [shared] = related_to(cat, sales).shared_slides
    assert (shared.content_id, shared.slides) == (arch, 1)


# --- a recording's related files include the other recordings that show its slides -----------------------------------

def test_two_recordings_that_show_the_same_slide_each_list_the_other(cat, tmp_path):
    monday = cat.add_source("recording", tmp_path / "Monday.mp4", 1000, "m" * 64)
    friday = cat.add_source("recording", tmp_path / "Friday.mp4", 1000, "f" * 64)
    slide = cat.add_slide(monday, 0x1234, "Radio 4490 overview with chip X9")
    cat.add_span(monday, SlideSpan(slide, ScreenKind.SLIDE, 0.0, 30.0))
    cat.add_span(friday, SlideSpan(slide, ScreenKind.SLIDE, 60.0, 90.0))
    assert [(s.content_id, s.slides) for s in related_to(cat, monday).shared_slides] == [(friday, 1)]
    assert [(s.content_id, s.slides) for s in related_to(cat, friday).shared_slides] == [(monday, 1)]


# --- two rebuilds of the version links at once ---------------------------------------------------------------------------

def test_two_rebuilds_at_once_never_collide(cat, db, tmp_path):
    for rev in ("A", "B", "C"):
        add_pdf_doc(cat, make_deck(tmp_path / f"Spec rev {rev}.pdf", [f"Spec {rev} body text"]))
    expected = links(cat)
    other, errors = Catalogue.connect(db), []

    def rebuild_meanwhile():
        try:
            rebuild_version_links(other)
        except Exception as error:  # noqa: BLE001 - the test reports it
            errors.append(error)

    try:
        with cat.transaction():
            rebuild_version_links(cat)  # its changes not yet committed
            meanwhile = threading.Thread(target=rebuild_meanwhile)
            meanwhile.start()
            time.sleep(0.5)  # the other rebuild is waiting now
        meanwhile.join(timeout=20)
    finally:
        other.close()
    assert errors == [] and links(cat) == expected
