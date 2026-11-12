import hashlib
import json

import pymupdf
import pytest

import slimstore.documents as documents_module
from slimstore.documents import UnreadableDocumentError, add_document, page_picture, process_document
from slimstore.kinds import DOCUMENT_TYPES, IMAGE_TYPES, kind_of
from slimstore.models import ScreenKind
from slimstore.package import FOLDERS
from slimstore.pipeline import process_recording
from slimstore.probe import sha256_of

PAGES = {".tiff": 2, ".cbz": 2, ".pptx": 4, ".odp": 4}  # 其余的样例都是一页
WITH_FIGURE = (".html", ".htm", ".xhtml", ".fb2", ".epub", ".mobi", ".docx", ".odt")  # 嵌着那张图的样例


def test_one_slide_per_page(cat, samples, tmp_path):
    ids = add_document(cat, samples.pdf, data_dir=tmp_path)
    assert len(ids) == 4
    s = cat.get_slide(ids[1])
    assert s.page_number == 2 and s.image_path is None and s.use_count == 1
    assert "launch moves to the second quarter" in s.text.lower()


def test_adding_the_same_pdf_again_adds_nothing(cat, samples, tmp_path):
    ids = add_document(cat, samples.pdf, data_dir=tmp_path)
    assert add_document(cat, samples.pdf, data_dir=tmp_path) == ids


def test_a_renamed_copy_is_recognised(cat, samples, tmp_path):   # Review Focus 5
    ids = add_document(cat, samples.pdf, data_dir=tmp_path)
    assert add_document(cat, samples.pdf_copy, data_dir=tmp_path) == ids


def test_a_file_that_is_not_a_pdf_adds_nothing(cat, tmp_path):
    bad = tmp_path / "broken.pdf"; bad.write_bytes(b"not a pdf")
    with pytest.raises(UnreadableDocumentError, match="not a PDF, or damaged"):
        add_document(cat, bad, data_dir=tmp_path)
    assert cat.find_source_by_sha256(hashlib.sha256(b"not a pdf").hexdigest()) is None


def test_a_password_protected_pdf_cannot_be_opened_and_adds_nothing(cat, locked_pdf, tmp_path):
    with pytest.raises(UnreadableDocumentError, match="password"):
        add_document(cat, locked_pdf, data_dir=tmp_path)
    assert cat.find_source_by_sha256(hashlib.sha256(locked_pdf.read_bytes()).hexdigest()) is None


def test_a_pdf_that_fails_partway_adds_nothing(cat, samples, tmp_path, monkeypatch):
    real = documents_module.render_page
    def fail_on_page_3(page, width):
        if page.number == 2:
            raise RuntimeError("disk full")
        return real(page, width)
    monkeypatch.setattr(documents_module, "render_page", fail_on_page_3)
    with pytest.raises(RuntimeError):
        add_document(cat, samples.pdf, data_dir=tmp_path)
    monkeypatch.undo()
    assert len(add_document(cat, samples.pdf, data_dir=tmp_path)) == 4


def test_adding_a_pdf_reports_each_page(cat, samples, tmp_path):
    seen = []
    add_document(cat, samples.pdf, data_dir=tmp_path, progress=seen.append)
    assert seen == [0.25, 0.5, 0.75, 1.0]


@pytest.mark.parametrize("suffix", sorted(DOCUMENT_TYPES | IMAGE_TYPES))
def test_every_new_type_is_read_page_by_page_with_its_words(cat, documents, tmp_path, suffix):
    path = documents.files[suffix]
    ids = add_document(cat, path, data_dir=tmp_path)
    source = cat.source(cat.get_slide(ids[0]).origin_source_id)
    assert source.kind == kind_of(path) == ("image" if suffix in IMAGE_TYPES else "document")
    assert [cat.get_slide(i).page_number for i in ids] == list(range(1, PAGES.get(suffix, 1) + 1))
    words = " ".join(" ".join(cat.get_slide(i).text for i in ids).lower().split())  # 换行不算
    assert "launch plan" in words


def test_pictures_are_read_by_ocr_page_by_page(cat, documents, tmp_path):
    ids = add_document(cat, documents.files[".tiff"], data_dir=tmp_path)
    assert [cat.get_slide(i).text.split("\n") for i in ids] == [["Launch plan", "Page one"], ["Budget review", "Page two"]]


def test_a_spreadsheet_keeps_its_numbers(cat, documents, tmp_path):
    [page] = add_document(cat, documents.files[".xlsx"], data_dir=tmp_path)
    assert "120000" in cat.get_slide(page).text and "150000" in cat.get_slide(page).text


@pytest.mark.parametrize("suffix", WITH_FIGURE)
def test_a_documents_embedded_picture_is_kept_as_a_figure(cat, documents, tmp_path, suffix):
    ids = add_document(cat, documents.files[suffix], data_dir=tmp_path)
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


@pytest.mark.parametrize("path", ["pdf", ".png", ".cbz"])
def test_pdfs_and_pictures_keep_no_figures(cat, samples, documents, tmp_path, path):
    ids = add_document(cat, samples.pdf if path == "pdf" else documents.files[path], data_dir=tmp_path)
    assert cat.figures_of(cat.get_slide(ids[0]).origin_source_id) == []
    assert not (tmp_path / "figures").exists()


def test_office_pages_are_drawn_while_the_file_is_converted(cat, documents, tmp_path):
    add_document(cat, documents.files[".pptx"], data_dir=tmp_path)
    sha = sha256_of(documents.files[".pptx"])
    assert all(page_picture(tmp_path.resolve(), sha, n).exists() for n in range(1, 5))
    assert [p.name for p in (tmp_path / "work").iterdir()] == []  # 转换用的文件夹已经删掉


@pytest.mark.parametrize("suffix, reason", [(".png", "not a picture, or damaged"),
                                            (".docx", "LibreOffice cannot open it"),
                                            (".epub", "cannot be read, or damaged")])
def test_a_damaged_file_adds_nothing(cat, documents, tmp_path, suffix, reason):
    broken = documents.broken[suffix]
    with pytest.raises(UnreadableDocumentError, match=reason):
        add_document(cat, broken, data_dir=tmp_path)
    assert cat.find_source_by_sha256(sha256_of(broken)) is None


def test_a_file_not_read_page_by_page_is_refused(cat, samples, tmp_path):
    with pytest.raises(ValueError, match="not a PDF, document or picture"):
        add_document(cat, samples.video, data_dir=tmp_path)


def manifest_of(report):
    return json.loads((report.package.package_dir / "manifest.json").read_text())


def test_a_document_gets_a_package_shaped_like_a_recordings(cat, documents, tmp_path):
    report = process_document(documents.files[".docx"], catalogue=cat, data_dir=tmp_path / "data",
                              out_dir=tmp_path / "out")
    package = report.package.package_dir
    m = manifest_of(report)
    assert package == (tmp_path / "out" / "Report.slim").resolve() and report.pages == 1
    assert list(m) == ["level", "source", "slides", "figures", "speaker_only", "sentences"]
    assert m["source"] == {"name": "Report.docx", "kind": "document", "size_bytes": documents.files[".docx"].stat().st_size,
                           "sha256": sha256_of(documents.files[".docx"]), "duration_s": None, "pages": 1}
    [slide] = m["slides"]
    assert slide["page"] == {"path": str(documents.files[".docx"]), "number": 1} and slide["spans"] == []
    assert "Launch plan" in slide["text"] and "image" not in slide
    [figure] = m["figures"]
    assert figure["page"] == 1 and (figure["width"], figure["height"]) == (320, 200)
    assert (package / figure["image"]).exists() and figure["image"].startswith("figures/")
    assert m["speaker_only"] == [] and m["sentences"] == []
    assert [p.name for p in (package / "slides").iterdir()] == [] and [p.name for p in (package / "thumbnails").iterdir()] == []
    assert cat.package_of(cat.find_source_by_sha256(m["source"]["sha256"])) == (package, report.package.after_bytes)


def test_a_pdf_and_a_picture_get_packages_with_every_folder_left_empty(cat, samples, documents, tmp_path):
    for path, pages in ((samples.pdf, 4), (documents.files[".png"], 1)):
        report = process_document(path, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
        package = report.package.package_dir
        assert sorted(p.name for p in package.iterdir()) == sorted(["manifest.json", *FOLDERS])
        assert all(not any((package / folder).iterdir()) for folder in FOLDERS)
        m = manifest_of(report)
        assert [s["page"]["number"] for s in m["slides"]] == list(range(1, pages + 1)) and m["figures"] == []


def test_processing_a_document_again_keeps_its_package_and_its_first_name(cat, samples, tmp_path):
    first = process_document(samples.pdf, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    again = process_document(samples.pdf_copy, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    assert again.package == first.package and again.package.package_dir.name == "Roadmap.slim"
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["Roadmap.slim"]


def test_two_files_with_the_same_name_get_packages_of_their_own(cat, documents, tmp_path):
    docx, odt = (process_document(documents.files[s], catalogue=cat, data_dir=tmp_path / "data",
                                  out_dir=tmp_path / "out") for s in (".docx", ".odt"))
    assert docx.package.package_dir.name == "Report.slim"
    assert odt.package.package_dir.name == f"Report {sha256_of(documents.files['.odt'])[:8]}.slim"


def test_a_recording_finds_its_slide_in_a_picture(cat, samples, documents, tmp_path):
    [page] = add_document(cat, documents.page_two, data_dir=tmp_path / "data")
    process_recording(samples.video_no_audio, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    recording = cat.find_source_by_sha256(sha256_of(samples.video_no_audio))
    shown = [(round(s.start_s), round(s.end_s)) for s in cat.spans_for(recording)
             if s.kind is ScreenKind.SLIDE and s.slide_id == page]
    assert shown == [(14, 24), (44, 52)]
