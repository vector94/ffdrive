import json
import os
import shutil
from datetime import UTC, datetime

import cv2
import pymupdf
import pytesseract
import pytest
from pptx import Presentation
from pptx.util import Inches

from decks import make_bloated_pdf, make_pdf_with_meta, make_pptx, make_signed_looking_pdf, make_signed_pdf_without_flags
from ffdrive.storage import scan
from ffdrive.processing import shrink_pdf as shrinking
from ffdrive.storage.inventory import Inventory
from ffdrive.core.kinds import LOCKED_OR_OLD_DECK, NOT_A_DECK
from ffdrive.processing.library import delete_results
from ffdrive.processing.match import find_or_add_slide
from ffdrive.processing.pdfs import add_pdf
from ffdrive.core.probe import sha256_of
from ffdrive.processing import decks
from ffdrive.processing.decks import UnreadableDeckError, add_pptx, find_soffice
from ffdrive.storage.scan import doc_number_from_name_or_meta, pdf_date, resolve_doc_date, scan_place
from ffdrive.processing.shrink_pdf import shrink_pdf

NEW_YEAR = 1_767_225_600  # 2026-01-01 00:00 UTC, in seconds since 1970


# --- where each document's date comes from ----------------------------------------------------------------------------

def test_scan_tracks_where_each_files_date_came_from(cat, tmp_path):   # Review Focus 1
    folder = tmp_path / "docs"
    folder.mkdir()
    make_pdf_with_meta(folder / "Roadmap Rev B.pdf", mod_date="D:20260315100000Z")
    make_pdf_with_meta(folder / "2026-01-20 Notes.pdf")
    make_pdf_with_meta(folder / "Sketch.pdf")
    (folder / "todo.txt").write_text("call Anna")
    for name in ("Sketch.pdf", "todo.txt"):
        os.utime(folder / name, (NEW_YEAR, NEW_YEAR))
    scan_place(cat, folder, name="Docs", kind="folder")
    by_name = {f.path.name: (f.date_source, f.doc_date) for f in Inventory(cat).files()}
    assert by_name == {"Roadmap Rev B.pdf": ("metadata", datetime(2026, 3, 15, 10, tzinfo=UTC)),
                       "2026-01-20 Notes.pdf": ("filename", datetime(2026, 1, 20, tzinfo=UTC)),
                       "Sketch.pdf": ("file_mtime", datetime(2026, 1, 1, tzinfo=UTC)),
                       "todo.txt": ("file_mtime", datetime(2026, 1, 1, tzinfo=UTC))}


def test_a_pdf_without_a_change_date_gives_its_creation_date(cat, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    make_pdf_with_meta(folder / "Roadmap.pdf", creation_date="D:20251224080000Z")
    scan_place(cat, folder, name="Docs")
    [row] = Inventory(cat).files()
    assert (row.date_source, row.doc_date) == ("metadata", datetime(2025, 12, 24, 8, tzinfo=UTC))


def test_a_deck_gives_its_date_title_author_and_number_from_its_properties(cat, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    make_pptx(folder / "Radio deck rev C.pptx", [("Radio 4490", ["Thermal"], "")], modified=datetime(2026, 2, 1, 9, 30),
              title="Radio 4490 overview", author="Anna", subject="1/155 19-FGC 101 0490 Uen")
    scan_place(cat, folder, name="Docs")
    [row] = Inventory(cat).files()
    assert (row.title, row.author, row.revision, row.doc_number) == (
        "Radio 4490 overview", "Anna", "C", "1/155 19-FGC 101 0490")
    assert (row.state, row.date_source, row.doc_date) == ("active", "metadata", datetime(2026, 2, 1, 9, 30, tzinfo=UTC))


@pytest.mark.parametrize("content, why", [
    (b"not a deck", NOT_A_DECK), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(504), LOCKED_OR_OLD_DECK)])
def test_a_deck_that_cannot_be_opened_is_flagged_and_keeps_its_fingerprint(cat, tmp_path, content, why):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "deck.pptx").write_bytes(content)
    os.utime(folder / "deck.pptx", (NEW_YEAR, NEW_YEAR))
    scan_place(cat, folder, name="Docs")
    [row] = Inventory(cat).files(("unreadable",))
    assert (row.note, row.content_id is not None, row.date_source) == (why, True, "file_mtime")


def test_a_rescan_keeps_the_date_and_number_of_an_unchanged_file_without_reading_it(cat, tmp_path, monkeypatch):
    folder = tmp_path / "docs"
    folder.mkdir()
    make_pdf_with_meta(folder / "Roadmap.pdf", mod_date="D:20260315100000Z", subject="ERS-4490")
    scan_place(cat, folder, name="Docs")
    monkeypatch.setattr(scan, "_read_pdf", lambda path: pytest.fail("an unchanged file was read again"))
    scan_place(cat, folder, name="Docs")
    [row] = Inventory(cat).files()
    assert (row.date_source, row.doc_date, row.doc_number) == (
        "metadata", datetime(2026, 3, 15, 10, tzinfo=UTC), "ERS-4490")


def test_a_file_recorded_before_dates_were_kept_is_read_again_once(cat, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    make_pdf_with_meta(folder / "Roadmap.pdf", mod_date="D:20260315100000Z")
    scan_place(cat, folder, name="Docs")
    cat.connection.execute("UPDATE files SET doc_date = NULL, date_source = 'unknown'")  # as an older scan left it
    scan_place(cat, folder, name="Docs")
    [row] = Inventory(cat).files()
    assert (row.date_source, row.doc_date) == ("metadata", datetime(2026, 3, 15, 10, tzinfo=UTC))


@pytest.mark.parametrize("raw, expected", [
    ("D:20260315100000Z", datetime(2026, 3, 15, 10, tzinfo=UTC)),
    ("D:20260315110000+01'00'", datetime(2026, 3, 15, 10, tzinfo=UTC)),
    ("D:20260315103000-05'30'", datetime(2026, 3, 15, 16, tzinfo=UTC)),
    ("D:2026", datetime(2026, 1, 1, tzinfo=UTC)),
    ("20260315", datetime(2026, 3, 15, tzinfo=UTC)),
    ("D:20261345000000Z", None), ("", None), (None, None), ("yesterday", None)])
def test_pdf_dates_are_read_in_utc(raw, expected):
    assert pdf_date(raw) == expected


MTIME = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("meta, name, expected", [
    (datetime(2026, 3, 15, 10, tzinfo=UTC), "2026-01-20 Notes.pdf", (datetime(2026, 3, 15, 10, tzinfo=UTC), "metadata")),
    (None, "2026-01-20 Notes.pdf", (datetime(2026, 1, 20, tzinfo=UTC), "filename")),
    (None, "Notes 2026-13-40.pdf", (MTIME, "file_mtime")),
    (None, "Notes 20260120.pdf", (MTIME, "file_mtime")),
    (None, "Notes.pdf", (MTIME, "file_mtime"))])
def test_a_documents_date_comes_from_inside_it_then_its_name_then_its_modified_time(meta, name, expected):
    assert resolve_doc_date(meta, name, MTIME) == expected


def test_without_any_date_the_date_is_unknown():
    assert resolve_doc_date(None, "Notes.pdf", None) == (None, "unknown")


@pytest.mark.parametrize("name, subject, number", [
    ("1_155 19-FGC 101 0490 Rev B.pdf", None, "1/155 19-FGC 101 0490"),
    ("155 19-FGC 101 0490 Uen.pptx", None, "155 19-FGC 101 0490"),
    ("1551-FGC_101_0490.pdf", None, "1551-FGC 101 0490"),
    ("Roadmap.pdf", "1/155 19-FGC 101 0490 Uen", "1/155 19-FGC 101 0490"),
    ("Roadmap.pdf", "ERS-4490", "ERS-4490"),
    ("Roadmap.pdf", " ERS-4490 ", "ERS-4490"),
    ("Roadmap.pdf", "ERS-4490 roadmap", None),   # a code inside a sentence is not written as a number
    ("RBS-6000 intro.pdf", None, None),          # a product name, not a document number
    ("Roadmap 2026-01-20.pdf", None, None),
    ("Roadmap.pdf", None, None)])
def test_doc_numbers_are_taken_only_when_written_in_full(name, subject, number):
    assert doc_number_from_name_or_meta(name, subject) == number


# --- PowerPoint decks -------------------------------------------------------------------------------------------------

SLIDES = [("Radio 4490", ["Baseband uses chip X9", "Output 120 W"], "Check thermal margin before the review"),
          ("Thermal budget", ["Fan speed 40%", "Heat sink rev C"], "")]


@pytest.fixture
def sample_pptx(tmp_path):
    return make_pptx(tmp_path / "Radio 4490 review.pptx", SLIDES)


def test_add_pptx_reads_slide_text_and_speaker_notes_even_without_soffice(cat, sample_pptx, tmp_path,
                                                                          no_libreoffice):   # Review Focus 5
    slide_ids = add_pptx(cat, sample_pptx, data_dir=tmp_path / "data")
    assert len(slide_ids) == 2
    first, second = (cat.get_slide(slide_id) for slide_id in slide_ids)
    assert "Radio 4490" in first.text and "Check thermal margin" in first.notes and second.notes == ""
    assert (first.page_number, second.page_number) == (1, 2)
    deck = cat.source(first.origin_source_id)
    assert (deck.kind, deck.path, deck.sha256) == ("pptx", sample_pptx.resolve(), sha256_of(sample_pptx))
    [entry] = [e for e in cat.last_run_log(deck.id) if e.event == "text-only fallback"]
    assert entry.step == "slides" and "LibreOffice is not installed" in entry.message


def test_without_libreoffice_each_slide_is_drawn_from_its_text_in_the_decks_shape(cat, sample_pptx, tmp_path,
                                                                                  no_libreoffice):
    first, second = (cat.get_slide(i) for i in add_pptx(cat, sample_pptx, data_dir=tmp_path / "data"))
    picture = cv2.imread(str(first.image_path))
    assert first.image_path.parent == tmp_path / "data" / "slides"
    assert picture.shape[:2] == (720, 960)  # a 4:3 deck, 960 pixels wide
    assert "Radio 4490" in pytesseract.image_to_string(picture)  # drawn where it stands on the slide
    assert first.phash != second.phash


@pytest.mark.skipif(not shutil.which("soffice"), reason="needs LibreOffice")
def test_with_libreoffice_each_slide_is_drawn_as_the_deck_shows_it_hidden_ones_too(cat, tmp_path):
    deck = make_pptx(tmp_path / "Radio 4490 (review).pptx",
                     [SLIDES[0], ("Hidden backup", ["Spare numbers"], ""), SLIDES[1]], hidden=(2,))
    slides = [cat.get_slide(i) for i in add_pptx(cat, deck, data_dir=tmp_path / "data")]
    assert [s.page_number for s in slides] == [1, 2, 3]
    assert "Hidden backup" in slides[1].text and "Thermal budget" in slides[2].text
    assert "Thermal budget" in pytesseract.image_to_string(cv2.imread(str(slides[2].image_path)))
    log = {e.event: e for e in cat.last_run_log(slides[0].origin_source_id)}
    assert "LibreOffice" in log["rendered"].message and "1 slide is hidden" in log["hidden"].message
    assert "1 of 3 slides has speaker notes" in log["notes"].message


def test_adding_the_same_deck_again_under_any_name_adds_nothing(cat, sample_pptx, tmp_path, no_libreoffice):
    ids = add_pptx(cat, sample_pptx, data_dir=tmp_path / "data")
    copy = shutil.copy(sample_pptx, tmp_path / "copy.pptx")
    assert add_pptx(cat, copy, data_dir=tmp_path / "data") == ids and len(cat.sources()) == 1


@pytest.mark.parametrize("content, why", [
    (b"not a deck", NOT_A_DECK), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(504), LOCKED_OR_OLD_DECK)])
def test_a_deck_that_cannot_be_read_adds_nothing(cat, tmp_path, content, why):
    bad = tmp_path / "bad.pptx"
    bad.write_bytes(content)
    with pytest.raises(UnreadableDeckError) as caught:
        add_pptx(cat, bad, data_dir=tmp_path / "data")
    assert caught.value.reason == why and cat.sources() == []


def test_a_deck_that_fails_partway_adds_nothing_and_leaves_no_pictures(cat, sample_pptx, tmp_path, no_libreoffice,
                                                                       monkeypatch):
    real, calls = cat.add_slide, []

    def failing(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(cat, "add_slide", failing)
    with pytest.raises(RuntimeError):
        add_pptx(cat, sample_pptx, data_dir=tmp_path / "data")
    assert cat.sources() == [] and not any((tmp_path / "data" / "slides").glob("*"))


def budget_deck(path):
    """A slide whose footnote was added before its table and its group, so it is drawn first."""
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[5])  # Title Only
    slide.shapes.title.text = "Budget"
    footnote = slide.shapes.add_textbox(Inches(1), Inches(6.5), Inches(4), Inches(0.5))
    footnote.text_frame.text = "Footnote"
    table = slide.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(6), Inches(2)).table
    for (row, column), text in {(0, 0): "Item", (0, 1): "Cost", (1, 0): "Fans", (1, 1): "120"}.items():
        table.cell(row, column).text = text
    group = slide.shapes.add_group_shape()
    group.shapes.add_textbox(Inches(1), Inches(4.5), Inches(3), Inches(1)).text_frame.text = "Grouped note"
    deck.save(path)
    return path


def test_a_slides_text_comes_title_first_then_top_to_bottom_with_tables_and_groups(cat, tmp_path, no_libreoffice):
    [slide_id] = add_pptx(cat, budget_deck(tmp_path / "budget.pptx"), data_dir=tmp_path / "data")
    assert cat.get_slide(slide_id).text.split("\n") == ["Budget", "Item | Cost", "Fans | 120", "Grouped note",
                                                         "Footnote"]


@pytest.mark.skipif(not shutil.which("soffice"), reason="needs LibreOffice")
def test_with_libreoffice_a_slides_text_still_comes_top_to_bottom(cat, tmp_path):
    [slide_id] = add_pptx(cat, budget_deck(tmp_path / "budget.pptx"), data_dir=tmp_path / "data")
    assert cat.get_slide(slide_id).text.split("\n") == ["Budget", "Item", "Cost", "Fans", "120", "Grouped note",
                                                         "Footnote"]  # no padding, no blank lines


def test_a_recording_that_shows_a_deck_slide_says_it_came_from_the_deck(cat, sample_pptx, tmp_path, no_libreoffice):
    first = cat.get_slide(add_pptx(cat, sample_pptx, data_dir=tmp_path / "data")[0])
    talk = cat.add_source("recording", tmp_path / "talk.mp4", 1000, "0" * 64)
    found = find_or_add_slide(cat, talk, cv2.imread(str(first.image_path)), first.text,
                              slides_dir=tmp_path / "data" / "slides")
    assert (found.slide_id, found.found) == (first.id, True) and found.reason.startswith("PowerPoint slide")


# --- shrinking PDFs without losing anything ---------------------------------------------------------------------------

def add_pdf_content(cat, path):
    return cat.get_slide(add_pdf(cat, path)[0]).origin_source_id


def pages_of(path):
    """Each page's text, and its picture at a small size."""
    with pymupdf.open(path) as doc:
        return [(page.get_text(), page.get_pixmap(matrix=pymupdf.Matrix(0.25, 0.25)).samples) for page in doc]


def package_log(cat, content_id):
    return [entry for entry in cat.last_run_log(content_id) if entry.step == "package"]


def test_shrink_pdf_keeps_a_smaller_copy_with_the_same_pages(cat, tmp_path):
    big = make_bloated_pdf(tmp_path / "Bloated.pdf")
    big_id = add_pdf_content(cat, big)
    report = shrink_pdf(cat, big_id, tmp_path / "out")
    assert report is not None and report.after_bytes < report.before_bytes == big.stat().st_size
    assert sorted(p.name for p in report.package_dir.iterdir()) == ["Bloated.pdf", "content.md", "manifest.json"]
    assert pages_of(report.package_dir / "Bloated.pdf") == pages_of(big)
    assert cat.package_of(big_id) == (report.package_dir, report.after_bytes)
    assert cat.package_meta(big_id).level == "pdf"
    manifest = json.loads((report.package_dir / "manifest.json").read_text())
    assert (manifest["level"], manifest["source"]["sha256"], manifest["source"]["pages"]) == ("pdf", sha256_of(big), 6)
    content = (report.package_dir / "content.md").read_text()
    assert content.startswith("# Bloated.pdf\n") and "## Page 6" in content and "Page 6, line 29" in content
    [entry] = package_log(cat, big_id)
    assert entry.event == "smaller" and "every page has the same text and picture" in entry.message


def test_shrink_pdf_drops_output_when_not_smaller(cat, tmp_path, monkeypatch):   # Review Focus 2
    tiny_id = add_pdf_content(cat, make_pdf_with_meta(tmp_path / "tiny.pdf"))
    monkeypatch.setattr(shrinking, "_rewrite", lambda source, dest: (shutil.copyfile(source, dest), "qpdf")[1])
    assert shrink_pdf(cat, tiny_id, tmp_path / "out") is None
    assert cat.package_of(tiny_id) is None and list((tmp_path / "out").iterdir()) == []
    [entry] = package_log(cat, tiny_id)
    assert entry.event == "kept as it is" and "would not make it smaller" in entry.message


def test_a_pdf_already_shrunk_gains_nothing_the_second_time(cat, tmp_path):
    first = shrink_pdf(cat, add_pdf_content(cat, make_bloated_pdf(tmp_path / "Bloated.pdf")), tmp_path / "out")
    again = tmp_path / "again" / "Bloated.pdf"
    again.parent.mkdir()
    shutil.copyfile(first.package_dir / "Bloated.pdf", again)
    assert shrink_pdf(cat, add_pdf_content(cat, again), tmp_path / "out2") is None


def test_shrink_pdf_without_qpdf_uses_pymupdf(cat, tmp_path, monkeypatch):   # Review Focus 5
    real = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None if name == "qpdf" else real(name, *a, **k))
    big = make_bloated_pdf(tmp_path / "Bloated.pdf")
    report = shrink_pdf(cat, add_pdf_content(cat, big), tmp_path / "out")
    assert report is not None and report.after_bytes < report.before_bytes
    assert json.loads((report.package_dir / "manifest.json").read_text())["tool"] == "pymupdf"
    assert pages_of(report.package_dir / "Bloated.pdf") == pages_of(big)


@pytest.mark.skipif(not shutil.which("qpdf"), reason="needs qpdf")
def test_shrink_pdf_uses_qpdf_when_installed(cat, tmp_path):
    report = shrink_pdf(cat, add_pdf_content(cat, make_bloated_pdf(tmp_path / "Bloated.pdf")), tmp_path / "out")
    assert json.loads((report.package_dir / "manifest.json").read_text())["tool"] == "qpdf"


def test_a_rewrite_that_changes_a_page_is_refused(cat, tmp_path, monkeypatch):
    big = make_bloated_pdf(tmp_path / "Bloated.pdf")
    big_id = add_pdf_content(cat, big)

    def losing_a_line(source, dest):
        with pymupdf.open(source) as doc:
            doc[2].add_redact_annot(doc[2].search_for("line 7:")[0])
            doc[2].apply_redactions()
            doc.save(dest, garbage=4, deflate=True)
        return "qpdf"

    monkeypatch.setattr(shrinking, "_rewrite", losing_a_line)
    assert shrink_pdf(cat, big_id, tmp_path / "out") is None and cat.package_of(big_id) is None
    [entry] = package_log(cat, big_id)
    assert entry.event == "kept as it is" and "page 3" in entry.message


def test_a_signed_pdf_is_never_rewritten(cat, tmp_path, monkeypatch):
    signed_id = add_pdf_content(cat, make_signed_looking_pdf(tmp_path / "Contract.pdf"))
    monkeypatch.setattr(shrinking, "_rewrite", lambda source, dest: pytest.fail("a signed PDF was rewritten"))
    assert shrink_pdf(cat, signed_id, tmp_path / "out") is None
    [entry] = package_log(cat, signed_id)
    assert entry.event == "kept as it is" and "signed" in entry.message


def test_shrinking_again_keeps_the_copy_already_made(cat, tmp_path, monkeypatch):
    big_id = add_pdf_content(cat, make_bloated_pdf(tmp_path / "Bloated.pdf"))
    first = shrink_pdf(cat, big_id, tmp_path / "out")
    monkeypatch.setattr(shrinking, "_rewrite", lambda source, dest: pytest.fail("the PDF was rewritten again"))
    assert shrink_pdf(cat, big_id, tmp_path / "out") == first


def test_deleting_a_pdfs_results_removes_its_smaller_copy_but_never_the_pdf(cat, tmp_path):
    big = make_bloated_pdf(tmp_path / "Bloated.pdf")
    big_id = add_pdf_content(cat, big)
    report = shrink_pdf(cat, big_id, tmp_path / "out")
    delete_results(cat, big_id, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    assert not report.package_dir.exists() and big.exists()


# --- LibreOffice on every platform -------------------------------------------------------------------------------------

def test_libreoffice_is_found_by_its_linux_name_too(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/bin/libreoffice" if name == "libreoffice" else None)
    assert find_soffice() == "/usr/bin/libreoffice"


def test_libreoffice_is_found_where_its_windows_installer_puts_it(monkeypatch):
    windows = r"C:\Program Files\LibreOffice\program\soffice.exe"
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: name if name == windows else None)
    assert find_soffice() == windows


def test_a_deck_is_copied_for_libreoffice_where_links_cannot_be_made(tmp_path, monkeypatch):
    deck = make_pptx(tmp_path / "Radio review.pptx", SLIDES)
    (tmp_path / "work").mkdir()

    def refused(self, target, target_is_directory=False):
        raise OSError("symbolic links need an administrator on Windows")

    monkeypatch.setattr(type(deck), "symlink_to", refused)
    placed = decks._place_deck(deck, tmp_path / "work")
    assert placed.name == "deck.pptx" and not placed.is_symlink() and placed.read_bytes() == deck.read_bytes()


def test_libreoffice_is_stopped_with_everything_it_started_on_windows_too(monkeypatch):
    calls = []

    class Running:
        pid = 4242

        def wait(self):
            calls.append("waited")

    monkeypatch.delattr(decks.os, "killpg", raising=False)  # as on Windows
    monkeypatch.setattr(decks.subprocess, "run", lambda command, **kwargs: calls.append(command))
    decks._stop(Running())
    assert calls == [["taskkill", "/F", "/T", "/PID", "4242"], "waited"]


def test_a_copy_that_cannot_be_made_keeps_the_pdf_as_it_is_and_says_why(cat, tmp_path, monkeypatch):
    big_id = add_pdf_content(cat, make_bloated_pdf(tmp_path / "Bloated.pdf"))

    def broken(source, dest):
        raise RuntimeError("cannot save: object 12 is damaged")

    monkeypatch.setattr(shrinking, "_rewrite", broken)
    assert shrink_pdf(cat, big_id, tmp_path / "out") is None
    assert list((tmp_path / "out").iterdir()) == [] and cat.package_of(big_id) is None
    [entry] = package_log(cat, big_id)
    assert entry.event == "kept as it is" and "could not be made" in entry.message
    assert "object 12 is damaged" in entry.data["error"]


# --- dates and revisions of files scanned before -----------------------------------------------------------------------

def test_files_scanned_before_dates_were_kept_get_them_without_being_hashed_again(cat, tmp_path, monkeypatch):
    folder = tmp_path / "docs"
    folder.mkdir()
    make_pdf_with_meta(folder / "Roadmap.pdf", mod_date="D:20260315100000Z")
    (folder / "talk.mp4").write_bytes(b"x" * 1000)
    scan_place(cat, folder, name="Docs")
    cat.connection.execute("UPDATE files SET doc_date = NULL, date_source = 'unknown'")  # as an older scan left it
    monkeypatch.setattr(scan, "sha256_of", lambda path: pytest.fail(f"{path.name} was hashed again"))
    scan_place(cat, folder, name="Docs")
    rows = {f.path.name: f for f in Inventory(cat).files()}
    assert (rows["Roadmap.pdf"].date_source, rows["talk.mp4"].date_source) == ("metadata", "file_mtime")
    assert rows["Roadmap.pdf"].doc_date == datetime(2026, 3, 15, 10, tzinfo=UTC)



def linked_deck(path, url):
    """A deck whose one picture is linked from `url` instead of being kept in the deck, with a hyperlink too."""
    from PIL import Image
    from pptx.opc.constants import RELATIONSHIP_TYPE
    from pptx.oxml.ns import qn

    Image.new("RGB", (32, 32), (200, 30, 30)).save(path.with_suffix(".png"))
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[5])
    slide.shapes.title.text = "Linked picture"
    slide.shapes.title.text_frame.paragraphs[0].runs[0].hyperlink.address = "https://example.com/roadmap"
    picture = slide.shapes.add_picture(str(path.with_suffix(".png")), Inches(1), Inches(2), Inches(3), Inches(3))
    link = slide.part.relate_to(url, RELATIONSHIP_TYPE.IMAGE, is_external=True)
    blip = picture._element.find(".//" + qn("a:blip"))
    del blip.attrib[qn("r:embed")]
    blip.set(qn("r:link"), link)
    deck.save(path)
    return path


def test_libreoffice_gets_a_copy_whose_links_to_load_point_nowhere(tmp_path):
    import zipfile

    deck = linked_deck(tmp_path / "linked.pptx", "http://127.0.0.1:9/pic.png")
    (tmp_path / "work").mkdir()
    placed = decks._place_deck(deck, tmp_path / "work")
    with zipfile.ZipFile(placed) as copy:
        relations = copy.read("ppt/slides/_rels/slide1.xml.rels").decode()
        assert "127.0.0.1" not in relations  # the picture is not fetched
        assert "https://example.com/roadmap" in relations  # a hyperlink is never fetched while drawing: kept
        assert copy.read("ppt/slides/slide1.xml") == zipfile.ZipFile(deck).read("ppt/slides/slide1.xml")
    with zipfile.ZipFile(deck) as original:  # the deck itself is never changed
        assert "127.0.0.1" in original.read("ppt/slides/_rels/slide1.xml.rels").decode()


@pytest.mark.skipif(not shutil.which("soffice"), reason="needs LibreOffice")
def test_libreoffice_never_reaches_out_for_a_picture_linked_from_the_web(cat, tmp_path):
    import http.server
    import threading

    asked = []

    class Watch(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server's name
            asked.append(self.path)
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Watch)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        deck = linked_deck(tmp_path / "linked.pptx", f"http://127.0.0.1:{server.server_port}/pic.png")
        add_pptx(cat, deck, data_dir=tmp_path / "data")
    finally:
        server.shutdown()
    assert asked == []  # offline: drawing a deck never touches the network, whatever LibreOffice's version


def test_a_pdf_holding_a_signature_is_never_rewritten_even_without_the_forms_flag(cat, tmp_path, monkeypatch):
    signed_id = add_pdf_content(cat, make_signed_pdf_without_flags(tmp_path / "Contract.pdf"))
    monkeypatch.setattr(shrinking, "_rewrite", lambda source, dest: pytest.fail("a signed PDF was rewritten"))
    assert shrink_pdf(cat, signed_id, tmp_path / "out") is None
