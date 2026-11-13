import json
import shutil
import zipfile

import pymupdf
import pytest

import ffdrive.processing.documents as documents_module
from ffdrive.processing.documents import UnreadableDocumentError, add_document, process_document
from ffdrive.core.kinds import DOCUMENT_TYPES, IMAGE_TYPES, kind_of
from ffdrive.processing.library import page_picture
from ffdrive.core.models import ScreenKind
from ffdrive.processing.package import FOLDERS
from ffdrive.processing.recordings import process_recording
from ffdrive.core.probe import sha256_of

PAGES = {".tiff": 2, ".cbz": 2, ".odp": 4}  # every other sample has one page
WITH_FIGURE = (".html", ".htm", ".xhtml", ".fb2", ".epub", ".mobi", ".docx", ".odt")  # the samples with the chart in


def sample(documents, suffix):
    """The sample of that kind; the MOBI sample is only made where Calibre is installed."""
    path = documents.files[suffix]
    if not path.exists():
        pytest.skip(f"no {suffix} sample: it needs Calibre")
    return path


def test_one_slide_per_page(cat, documents, tmp_path):
    ids = add_document(cat, documents.files[".odp"], data_dir=tmp_path)
    assert len(ids) == 4
    s = cat.get_slide(ids[1])
    assert s.page_number == 2 and s.image_path is None and s.use_count == 1
    assert "launch moves to the second quarter" in " ".join(s.text.lower().split())


def test_adding_the_same_document_again_adds_nothing(cat, documents, tmp_path):
    ids = add_document(cat, documents.files[".docx"], data_dir=tmp_path)
    assert add_document(cat, documents.files[".docx"], data_dir=tmp_path) == ids


def test_a_renamed_copy_is_recognised(cat, documents, tmp_path):
    ids = add_document(cat, documents.files[".docx"], data_dir=tmp_path)
    copy = tmp_path / "Report (1).docx"
    shutil.copyfile(documents.files[".docx"], copy)
    assert add_document(cat, copy, data_dir=tmp_path) == ids


def test_a_document_that_fails_partway_adds_nothing(cat, documents, tmp_path, monkeypatch):
    real = documents_module.render_page
    def fail_on_page_2(page, width):
        if page.number == 1:
            raise RuntimeError("disk full")
        return real(page, width)
    monkeypatch.setattr(documents_module, "render_page", fail_on_page_2)
    with pytest.raises(RuntimeError):
        add_document(cat, documents.files[".tiff"], data_dir=tmp_path)
    monkeypatch.undo()
    assert len(add_document(cat, documents.files[".tiff"], data_dir=tmp_path)) == 2


def test_adding_a_document_reports_each_page(cat, documents, tmp_path):
    seen = []
    add_document(cat, documents.files[".odp"], data_dir=tmp_path, progress=seen.append)
    assert seen == [0.25, 0.5, 0.75, 1.0]


@pytest.mark.parametrize("suffix", sorted(DOCUMENT_TYPES | IMAGE_TYPES))
def test_every_new_type_is_read_page_by_page_with_its_words(cat, documents, tmp_path, suffix):
    path = sample(documents, suffix)
    ids = add_document(cat, path, data_dir=tmp_path)
    source = cat.source(cat.get_slide(ids[0]).origin_source_id)
    assert source.kind == kind_of(path) == ("image" if suffix in IMAGE_TYPES else "document")
    assert [cat.get_slide(i).page_number for i in ids] == list(range(1, PAGES.get(suffix, 1) + 1))
    words = " ".join(" ".join(cat.get_slide(i).text for i in ids).lower().split())  # line breaks do not count
    assert "launch plan" in words


def test_pictures_are_read_by_ocr_page_by_page(cat, documents, tmp_path):
    ids = add_document(cat, documents.files[".tiff"], data_dir=tmp_path)
    assert [cat.get_slide(i).text.split("\n") for i in ids] == [["Launch plan", "Page one"], ["Budget review", "Page two"]]


def test_a_spreadsheet_keeps_its_numbers(cat, documents, tmp_path):
    [page] = add_document(cat, documents.files[".xlsx"], data_dir=tmp_path)
    assert "120000" in cat.get_slide(page).text and "150000" in cat.get_slide(page).text


@pytest.mark.parametrize("suffix", WITH_FIGURE)
def test_a_documents_embedded_picture_is_kept_as_a_figure(cat, documents, tmp_path, suffix):
    ids = add_document(cat, sample(documents, suffix), data_dir=tmp_path)
    [figure] = cat.figures_of(cat.get_slide(ids[0]).origin_source_id)
    assert (figure.page_number, figure.width, figure.height) == (1, 320, 200)
    assert figure.image_path.parent == (tmp_path / "figures").resolve() and figure.image_path.exists()
    x0, y0, x1, y1 = figure.bbox
    assert 0 <= x0 < x1 and 0 <= y0 < y1
    with pymupdf.open(figure.image_path) as picture:
        assert picture[0].get_image_info()[0]["width"] == 320


def test_the_same_picture_in_several_documents_is_stored_once(cat, documents, tmp_path):
    figures = set()
    for suffix in (".html", ".htm", ".xhtml"):
        ids = add_document(cat, documents.files[suffix], data_dir=tmp_path)
        figures |= {f.image_path for f in cat.figures_of(cat.get_slide(ids[0]).origin_source_id)}
    assert figures == {(tmp_path / "figures" / f"{sha256_of(documents.chart)}.png").resolve()}


@pytest.mark.parametrize("suffix", [".png", ".cbz"])
def test_pictures_keep_no_figures(cat, documents, tmp_path, suffix):
    ids = add_document(cat, documents.files[suffix], data_dir=tmp_path)
    assert cat.figures_of(cat.get_slide(ids[0]).origin_source_id) == []
    assert not (tmp_path / "figures").exists()


def test_office_pages_are_drawn_while_the_file_is_converted(cat, documents, tmp_path):
    add_document(cat, documents.files[".odp"], data_dir=tmp_path)
    sha = sha256_of(documents.files[".odp"])
    assert all(page_picture(tmp_path.resolve(), sha, n).exists() for n in range(1, 5))
    assert [p.name for p in (tmp_path / "work").iterdir()] == []  # the folder used for converting is gone


@pytest.mark.parametrize("suffix, reason", [(".png", "not a picture, or damaged"),
                                            (".docx", "LibreOffice cannot open it"),
                                            (".epub", "cannot be read, or damaged")])
def test_a_damaged_file_adds_nothing(cat, documents, tmp_path, suffix, reason):
    broken = documents.broken[suffix]
    with pytest.raises(UnreadableDocumentError, match=reason):
        add_document(cat, broken, data_dir=tmp_path)
    assert cat.find_source_by_sha256(sha256_of(broken)) is None


@pytest.mark.parametrize("name", ["video", "pdf"])
def test_a_file_that_is_not_a_document_or_picture_is_refused(cat, samples, tmp_path, name):
    with pytest.raises(ValueError, match="not a document or picture"):  # a PDF has its own pipeline (pdfs.py)
        add_document(cat, getattr(samples, name), data_dir=tmp_path)


def test_without_libreoffice_an_office_file_says_why(cat, documents, tmp_path, monkeypatch):
    monkeypatch.setattr(documents_module, "find_soffice", lambda: None)
    with pytest.raises(UnreadableDocumentError, match="LibreOffice is not installed"):
        add_document(cat, documents.files[".docx"], data_dir=tmp_path)


def manifest_of(report):
    return json.loads((report.package.package_dir / "manifest.json").read_text())


def test_a_document_gets_a_package_shaped_like_a_recordings(cat, documents, tmp_path):
    report = process_document(documents.files[".docx"], catalogue=cat, data_dir=tmp_path / "data",
                              out_dir=tmp_path / "out")
    package = report.package.package_dir
    m = manifest_of(report)
    assert package == (tmp_path / "out" / "Report.ffdrive").resolve() and report.pages == 1
    assert list(m) == ["level", "motion_warning", "source", "origins", "slides", "figures", "speaker_only",
                       "sentences"]
    assert m["level"] is None  # levels are for the smaller versions of recordings
    source = dict(m["source"])
    assert source.pop("modified_at") is not None
    assert source == {"name": "Report.docx", "path": str(documents.files[".docx"]), "kind": "document",
                      "size_bytes": documents.files[".docx"].stat().st_size,
                      "sha256": sha256_of(documents.files[".docx"]), "duration_s": None, "pages": 1}
    [slide] = m["slides"]
    assert slide["document"] == {"path": str(documents.files[".docx"]), "page": 1} and slide["spans"] == []
    assert "Launch plan" in slide["text"] and "image" not in slide
    [figure] = m["figures"]
    assert figure["page"] == 1 and (figure["width"], figure["height"]) == (320, 200)
    assert (package / figure["image"]).exists() and figure["image"].startswith("figures/")
    assert m["speaker_only"] == [] and m["sentences"] == []
    assert [p.name for p in (package / "slides").iterdir()] == [] and [p.name for p in (package / "thumbnails").iterdir()] == []
    assert cat.package_of(cat.find_source_by_sha256(m["source"]["sha256"])) == (package, report.package.after_bytes)


def test_pictures_get_packages_with_every_folder_left_empty(cat, documents, tmp_path):
    for path, pages in ((documents.files[".tiff"], 2), (documents.files[".png"], 1)):
        report = process_document(path, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
        package = report.package.package_dir
        assert sorted(p.name for p in package.iterdir()) == sorted(["manifest.json", *FOLDERS])
        assert all(not any((package / folder).iterdir()) for folder in FOLDERS)
        m = manifest_of(report)
        assert [s["image"]["page"] for s in m["slides"]] == list(range(1, pages + 1)) and m["figures"] == []


def test_processing_a_document_again_keeps_its_package_and_its_first_name(cat, documents, tmp_path):
    copy = tmp_path / "Report copy.docx"
    shutil.copyfile(documents.files[".docx"], copy)
    first = process_document(documents.files[".docx"], catalogue=cat, data_dir=tmp_path / "data",
                             out_dir=tmp_path / "out")
    again = process_document(copy, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    assert again.package == first.package and again.package.package_dir.name == "Report.ffdrive"
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["Report.ffdrive"]
    assert first.content_id == again.content_id == cat.find_source_by_sha256(sha256_of(copy))


def test_two_files_with_the_same_name_get_packages_of_their_own(cat, documents, tmp_path):
    docx, odt = (process_document(documents.files[s], catalogue=cat, data_dir=tmp_path / "data",
                                  out_dir=tmp_path / "out") for s in (".docx", ".odt"))
    assert docx.package.package_dir.name == "Report.ffdrive"
    assert odt.package.package_dir.name == f"Report {sha256_of(documents.files['.odt'])[:8]}.ffdrive"


def test_a_recording_finds_its_slide_in_a_picture(cat, samples, documents, tmp_path):
    [page] = add_document(cat, documents.page_two, data_dir=tmp_path / "data")
    process_recording(samples.video_no_audio, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    recording = cat.find_source_by_sha256(sha256_of(samples.video_no_audio))
    shown = [(round(s.start_s), round(s.end_s)) for s in cat.spans_for(recording)
             if s.kind is ScreenKind.SLIDE and s.slide_id == page]
    assert shown == [(14, 24), (44, 52)]


# --- converted offline: a picture linked from elsewhere is never fetched ------------------------------------------------

LINKED = "http://example.invalid/chart.png"  # a picture the file only links to, which LibreOffice would fetch
CLICKED = "https://example.invalid/site"  # a hyperlink, only followed when clicked


def rewritten(src, dest, part: str, change) -> None:
    """A copy of a zip file with one part changed."""
    with zipfile.ZipFile(src) as source, zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as copy:
        for item in source.infolist():
            data = source.read(item)
            copy.writestr(item, change(data) if item.filename == part else data)


def linked_docx(documents, dest):
    rels = (f'<Relationship Id="rIdLinked" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            f'image" Target="{LINKED}" TargetMode="External"/><Relationship Id="rIdClicked" Type="http://schemas.'
            f'openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="{CLICKED}" TargetMode="External"/>')
    rewritten(documents.files[".docx"], dest, "word/_rels/document.xml.rels",
              lambda xml: xml.replace(b"</Relationships>", rels.encode() + b"</Relationships>"))
    return dest


def linked_odt(documents, dest):
    frame = (f'<draw:frame draw:name="linked" svg:width="2cm" svg:height="2cm"><draw:image xlink:href="{LINKED}" '
             f'xlink:type="simple" xlink:show="embed" xlink:actuate="onLoad"/></draw:frame>'
             f'<text:a xlink:type="simple" xlink:href="{CLICKED}">our site</text:a>')
    rewritten(documents.files[".odt"], dest, "content.xml", lambda xml: xml.replace(b"</text:p>", frame.encode() + b"</text:p>", 1))
    return dest


def parts(path) -> bytes:
    with zipfile.ZipFile(path) as archive:
        return b"".join(archive.read(name) for name in archive.namelist() if name.endswith((".xml", ".rels")))


@pytest.mark.parametrize("make", [linked_docx, linked_odt])
def test_an_office_file_is_converted_from_a_copy_whose_linked_pictures_point_nowhere(documents, tmp_path, make):
    original = make(documents, tmp_path / f"Linked{'.docx' if make is linked_docx else '.odt'}")
    before = original.read_bytes()
    work = tmp_path / "work"
    work.mkdir()
    converted = documents_module.offline_input(original, work)
    assert converted.parent == work and original.read_bytes() == before  # the file itself is never changed (N1.5)
    assert LINKED.encode() in parts(original) and LINKED.encode() not in parts(converted)
    assert CLICKED.encode() in parts(converted)  # hyperlinks stay: nothing is fetched until clicked


def test_an_office_file_that_links_to_nothing_is_converted_as_it_is(documents, tmp_path):
    assert documents_module.offline_input(documents.files[".xlsx"], tmp_path) == documents.files[".xlsx"]


@pytest.mark.parametrize("make", [linked_docx, linked_odt])
def test_an_office_file_with_a_linked_picture_is_read_and_its_text_kept(cat, documents, tmp_path, make):
    original = make(documents, tmp_path / f"Linked{'.docx' if make is linked_docx else '.odt'}")
    [page] = add_document(cat, original, data_dir=tmp_path / "data")
    assert "Launch plan" in cat.get_slide(page).text
    assert [p.name for p in (tmp_path / "data" / "work").iterdir()] == []  # the converted copy is gone too


def test_an_office_file_whose_links_cannot_be_read_is_refused_rather_than_converted_as_it_is(cat, documents, tmp_path):
    broken = tmp_path / "Broken links.docx"
    rewritten(documents.files[".docx"], broken, "word/_rels/document.xml.rels",
              lambda xml: xml.replace(b"</Relationships>", b'<Relationship TargetMode="External"'))
    with pytest.raises(UnreadableDocumentError, match="cannot be read, or damaged"):
        add_document(cat, broken, data_dir=tmp_path)


# --- searchable at once (Stage 2) ---------------------------------------------------------------------------------

@pytest.mark.parametrize("suffix, words", [(".docx", "launch plan"), (".tiff", "budget review")])
def test_a_document_or_a_picture_is_searchable_by_its_words_at_once_with_its_date(cat, documents, tmp_path, suffix,
                                                                                   words):
    ids = add_document(cat, documents.files[suffix], data_dir=tmp_path)
    content = cat.get_slide(ids[0]).origin_source_id
    pieces = cat.pieces_of(content)
    assert [p.page_number for p in pieces] == list(range(1, PAGES.get(suffix, 1) + 1))
    assert words in " ".join(p.resolved_text.lower() for p in pieces)
    assert all(p.source_date is not None and p.date_source != "unknown" for p in pieces)  # the date filters work
    queued = cat.connection.execute("SELECT count(DISTINCT o.piece_id) FROM outbox o JOIN pieces p ON p.id = o.piece_id "
                                    "WHERE p.content_id = %s AND o.op = 'upsert_piece'", (content,)).fetchone()[0]
    assert queued == len(pieces)
