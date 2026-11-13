import shutil
import subprocess
import zipfile
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET

import openpyxl
import piexif
import pikepdf
import pymupdf
import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from pptx import Presentation

from ffdrive.storage.content import (ODF_META_LEFT_OUT, ODF_PARTS_LEFT_OUT, OFFICE_APP_LEFT_OUT, OFFICE_CORE_LEFT_OUT,
                               PDF_INFO_LEFT_OUT, PDF_LEFT_OUT_ANYWHERE, EPUB_LEFT_OUT, content_fingerprint)
from ffdrive.core.probe import sha256_of

CORE = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
DCTERMS = "http://purl.org/dc/terms/"
DC = "http://purl.org/dc/elements/1.1/"
APP = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
ODF_META = "urn:oasis:names:tc:opendocument:xmlns:meta:1.0"
OPF = "http://www.idpf.org/2007/opf"


def fingerprint(path: Path):
    return content_fingerprint(path, sha256_of(path))


def same(a: Path, b: Path) -> bool:
    """Whether two files have the same content fingerprint; both must have one."""
    first, second = fingerprint(a), fingerprint(b)
    assert first.sha256 and second.sha256, (first.note, second.note)
    return first.sha256 == second.sha256


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def repack(src: Path, dst: Path, change=None, add=(), first: str | None = None,
           compression=zipfile.ZIP_DEFLATED) -> Path:
    """Pack a zip again in reverse order, with another compression. `change(name, data)` gives the new bytes, or None
    to leave the file out; `add` adds new files; `first` is the file that must come first, uncompressed, such as the
    mimetype of ODF and EPUB."""
    with zipfile.ZipFile(src) as archive:
        items = [(info.filename, archive.read(info.filename)) for info in archive.infolist()]
    if change is not None:
        items = [(name, change(name, data)) for name, data in items]
        items = [(name, data) for name, data in items if data is not None]
    items = (items + list(add))[::-1]
    items.sort(key=lambda item: item[0] != first)
    with zipfile.ZipFile(dst, "w") as archive:
        for name, data in items:
            archive.writestr(name, data, compress_type=zipfile.ZIP_STORED if name == first else compression)
    return dst


def edit_part(part: str, edit):
    """For repack: change only the XML file named `part`, where `edit(root)` changes its element tree in place."""
    def change(name: str, data: bytes) -> bytes:
        if name != part:
            return data
        root = ET.fromstring(data)
        edit(root)
        return ET.tostring(root, encoding="UTF-8", xml_declaration=True)
    return change


def set_child(parent: ET.Element, namespace: str, name: str, text: str) -> None:
    """Set the text of the child element named `name` to `text`; add that child when there is none."""
    child = next((c for c in parent if local(c.tag) == name), None)
    if child is None:
        child = ET.SubElement(parent, f"{{{namespace}}}{name}")
    child.text = text


def soffice(work: Path, *args) -> None:
    subprocess.run(["soffice", f"-env:UserInstallation={(work / 'profile').resolve().as_uri()}", "--headless",
                    *map(str, args)], check=True, capture_output=True, timeout=300)


def ffmpeg(*args) -> None:
    subprocess.run(["ffmpeg", "-y", "-v", "error", *map(str, args)], check=True)


# --- PDF ----------------------------------------------------------------------------------------------

def saved_with_pikepdf(src: Path, dst: Path, change=None, **options) -> Path:
    with pikepdf.open(src) as pdf:
        if change is not None:
            change(pdf)
        pdf.save(dst, **options)
    return dst


def made_pdf(path: Path, text: str, field_value: str | None = None) -> Path:
    """Make a new one-page PDF with PyMuPDF, which gives it a new creation time, change time and ID every time."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=20)
    if field_value is not None:
        widget = pymupdf.Widget()
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        widget.field_name = "budget"
        widget.field_value = field_value
        widget.rect = pymupdf.Rect(72, 100, 300, 130)
        page.add_widget(widget)
    doc.save(path)
    doc.close()
    return path


@pytest.mark.parametrize("key", PDF_INFO_LEFT_OUT)
def test_a_pdf_with_one_save_field_changed_has_the_same_content(samples, tmp_path, key):
    changed = saved_with_pikepdf(samples.pdf, tmp_path / "changed.pdf",
                                 lambda pdf: pdf.docinfo.__setitem__(key, "D:20301231235959"))
    assert same(samples.pdf, changed)
    assert fingerprint(changed).left_out[key.lstrip("/")] == "D:20301231235959"


@pytest.mark.parametrize("key", PDF_LEFT_OUT_ANYWHERE)
def test_a_pdf_with_metadata_a_change_date_or_a_programs_private_data_added_has_the_same_content(samples, tmp_path,
                                                                                                 key):
    def add(pdf):
        if key == "/Metadata":
            with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as meta:
                meta["xmp:CreatorTool"] = "Some editor"
        elif key == "/LastModified":
            pdf.pages[0].obj[key] = pikepdf.String("D:20301231235959")
        else:
            pdf.pages[0].obj[key] = pikepdf.Dictionary(
                {"/Editor": pikepdf.Dictionary({"/LastModified": pikepdf.String("D:20301231235959")})})
    changed = saved_with_pikepdf(samples.pdf, tmp_path / "changed.pdf", add)
    assert same(samples.pdf, changed) and key.lstrip("/") in fingerprint(changed).left_out


@pytest.mark.parametrize("options", [
    {"object_stream_mode": pikepdf.ObjectStreamMode.generate},
    {"stream_decode_level": pikepdf.StreamDecodeLevel.generalized, "compress_streams": False},
    {"recompress_flate": True},
    {"linearize": True}], ids=["object streams", "streams not compressed", "compressed again", "linearized"])
def test_a_pdf_packed_another_way_has_the_same_content(samples, tmp_path, options):
    packed = saved_with_pikepdf(samples.pdf, tmp_path / "packed.pdf", **options)
    assert packed.read_bytes() != samples.pdf.read_bytes() and same(samples.pdf, packed)


def test_a_pdf_with_an_incremental_update_of_its_dates_has_the_same_content(samples, tmp_path):
    updated = tmp_path / "updated.pdf"
    shutil.copyfile(samples.pdf, updated)
    with pymupdf.open(updated) as doc:
        doc.set_metadata({"modDate": "D:20301231235959", "producer": "another program"})
        doc.saveIncr()
    assert updated.stat().st_size > samples.pdf.stat().st_size and same(samples.pdf, updated)


def test_the_same_pdf_made_twice_has_the_same_content_and_one_more_character_does_not(tmp_path):
    first, second = made_pdf(tmp_path / "a.pdf", "Launch plan"), made_pdf(tmp_path / "b.pdf", "Launch plan")
    assert first.read_bytes() != second.read_bytes() and same(first, second)
    assert not same(first, made_pdf(tmp_path / "c.pdf", "Launch plan."))


@pytest.mark.parametrize("key", ["/Title", "/Author", "/Subject", "/Keywords"])
def test_a_pdf_with_another_title_author_subject_or_keywords_is_different(samples, tmp_path, key):
    changed = saved_with_pikepdf(samples.pdf, tmp_path / "changed.pdf",
                                 lambda pdf: pdf.docinfo.__setitem__(key, "Something else"))
    assert not same(samples.pdf, changed)


def test_a_pdf_with_an_annotation_or_an_attachment_added_is_different(samples, tmp_path):
    with pymupdf.open(samples.pdf) as doc:
        doc[0].add_text_annot((50, 50), "check this number")
        doc.save(tmp_path / "annotated.pdf")
    with pymupdf.open(samples.pdf) as doc:
        doc.embfile_add("notes.txt", b"the budget sheet")
        doc.save(tmp_path / "attached.pdf")
    assert not same(samples.pdf, tmp_path / "annotated.pdf") and not same(samples.pdf, tmp_path / "attached.pdf")


def test_a_pdf_form_with_another_value_is_different(tmp_path):
    first = made_pdf(tmp_path / "a.pdf", "Budget", field_value="120000")
    assert same(first, made_pdf(tmp_path / "b.pdf", "Budget", field_value="120000"))
    assert not same(first, made_pdf(tmp_path / "c.pdf", "Budget", field_value="150000"))


def test_a_pdf_that_cannot_be_opened_has_a_note_and_no_fingerprint(locked_pdf, tmp_path):
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf at all")
    assert (fingerprint(locked_pdf).sha256, fingerprint(locked_pdf).note) == (None, "password-protected")
    assert (fingerprint(broken).sha256, fingerprint(broken).note) == (None, "not a PDF, or damaged")


# --- DOCX, PPTX, XLSX, XPS ----------------------------------------------------------------------------

def test_an_office_file_packed_again_has_the_same_content(documents, tmp_path):
    for suffix in (".docx", ".pptx", ".xlsx", ".xps"):
        original = documents.files[suffix]
        packed = repack(original, tmp_path / f"packed{suffix}", compression=zipfile.ZIP_STORED)
        assert same(original, packed), suffix


@pytest.mark.parametrize("field", OFFICE_CORE_LEFT_OUT)
def test_an_office_file_with_one_core_save_field_changed_has_the_same_content(documents, tmp_path, field):
    original = documents.files[".docx"]
    namespace = DCTERMS if field in ("created", "modified") else CORE
    changed = repack(original, tmp_path / "changed.docx",
                     edit_part("docProps/core.xml", lambda root: set_child(root, namespace, field, "2030-12-31")))
    assert same(original, changed) and fingerprint(changed).left_out[field] == "2030-12-31"


@pytest.mark.parametrize("field", OFFICE_APP_LEFT_OUT)
def test_an_office_file_with_one_app_save_field_changed_has_the_same_content(documents, tmp_path, field):
    original = documents.files[".docx"]
    changed = repack(original, tmp_path / "changed.docx",
                     edit_part("docProps/app.xml", lambda root: set_child(root, APP, field, "999")))
    assert same(original, changed) and fingerprint(changed).left_out[field] == "999"


def test_an_office_file_without_app_properties_or_with_a_thumbnail_has_the_same_content(documents, tmp_path):
    original = documents.files[".docx"]

    def without_app(name, data):
        if name == "docProps/app.xml":
            return None
        if name == "[Content_Types].xml":
            return edit_part(name, lambda root: [root.remove(e) for e in list(root)
                                                 if e.get("PartName") == "/docProps/app.xml"])(name, data)
        if name == "_rels/.rels":
            return edit_part(name, lambda root: [root.remove(e) for e in list(root)
                                                 if e.get("Target") == "docProps/app.xml"])(name, data)
        return data

    def with_thumbnail(name, data):
        if name == "[Content_Types].xml":
            return edit_part(name, lambda root: ET.SubElement(
                root, f"{{{root.tag[1:].split('}')[0]}}}Default", Extension="jpeg", ContentType="image/jpeg"))(name, data)
        if name == "_rels/.rels":
            return edit_part(name, lambda root: ET.SubElement(
                root, f"{{{root.tag[1:].split('}')[0]}}}Relationship", Id="rIdThumbnail", Target="docProps/thumbnail.jpeg",
                Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"))(name, data)
        return data

    thumbnail = tmp_path / "thumbnail.jpeg"
    Image.new("RGB", (32, 24), "white").save(thumbnail)
    assert same(original, repack(original, tmp_path / "no app.docx", without_app))
    with_one = repack(original, tmp_path / "thumbnail.docx", with_thumbnail,
                      add=[("docProps/thumbnail.jpeg", thumbnail.read_bytes())])
    assert same(original, with_one) and "thumbnail" in fingerprint(with_one).left_out


@pytest.mark.parametrize("part, namespace, field", [("docProps/core.xml", DC, "title"),
                                                    ("docProps/core.xml", DC, "creator"),
                                                    ("docProps/app.xml", APP, "Company"),
                                                    ("docProps/app.xml", APP, "Template")])
def test_an_office_file_with_another_title_author_or_company_is_different(documents, tmp_path, part, namespace,
                                                                          field):
    original = documents.files[".docx"]
    changed = repack(original, tmp_path / "changed.docx",
                     edit_part(part, lambda root: set_child(root, namespace, field, "Something else")))
    assert not same(original, changed)


def test_an_office_file_with_one_more_character_is_different(documents, tmp_path):
    original = documents.files[".docx"]
    changed = repack(original, tmp_path / "changed.docx",
                     lambda name, data: data.replace(b"Launch plan", b"Launch plans") if name == "word/document.xml"
                     else data)
    assert not same(original, changed)


def deck(path: Path, notes: str = "Mention the pilot team.", hidden: bool = False,
         modified: datetime = datetime(2026, 11, 12, 10, 0, 0)) -> Path:
    """Make a two-slide deck with python-pptx; the second slide can be hidden."""
    presentation = Presentation()
    for title in ("Launch plan", "Budget"):
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        slide.shapes.title.text = title
        slide.notes_slide.notes_text_frame.text = notes
    if hidden:
        presentation.slides[1]._element.set("show", "0")
    presentation.core_properties.modified = modified
    presentation.save(path)
    return path


def test_a_deck_saved_at_another_time_has_the_same_content_and_a_speaker_note_or_a_hidden_slide_does_not(tmp_path):
    original = deck(tmp_path / "a.pptx")
    assert same(original, deck(tmp_path / "b.pptx", modified=datetime(2030, 1, 1)))
    assert not same(original, deck(tmp_path / "notes.pptx", notes="Mention the pilot team twice."))
    assert not same(original, deck(tmp_path / "hidden.pptx", hidden=True))


def workbook(path: Path, formula: str, modified: datetime = datetime(2026, 11, 12, 10, 0, 0)) -> Path:
    book = openpyxl.Workbook()
    book.active["A1"] = formula
    book.properties.modified = modified
    book.save(path)
    return path


def test_a_formula_that_shows_the_same_result_is_still_a_different_spreadsheet(tmp_path):
    original = workbook(tmp_path / "a.xlsx", "=1+1")
    assert same(original, workbook(tmp_path / "b.xlsx", "=1+1", modified=datetime(2030, 1, 1)))
    assert not same(original, workbook(tmp_path / "c.xlsx", "=2*1"))


def test_an_xps_with_other_words_is_different(documents, tmp_path):
    original = documents.files[".xps"]
    changed = repack(original, tmp_path / "changed.xps",
                     lambda name, data: data.replace(b"Launch plan", b"Launch plans") if name.endswith(".fpage")
                     else data)
    assert not same(original, changed)


def test_an_office_file_saved_again_by_libreoffice_is_not_matched(documents, tmp_path):
    # LibreOffice writes every part anew; showing that it still holds the same content needs a similarity check
    soffice(tmp_path, "--convert-to", "docx:MS Word 2007 XML", "--outdir", tmp_path / "again", documents.files[".docx"])
    assert not same(documents.files[".docx"], tmp_path / "again" / "Report.docx")


def test_an_office_file_that_cannot_be_read_has_a_note(documents):
    found = fingerprint(documents.broken[".docx"])
    assert found.sha256 is None and found.note.startswith("cannot be read")


# --- ODT, ODP -----------------------------------------------------------------------------------------

def odf_meta(field: str, text: str):
    namespace = DC if field in ("date", "creator", "title") else ODF_META
    return edit_part("meta.xml", lambda root: set_child(next(c for c in root if local(c.tag) == "meta"), namespace,
                                                        field, text))


def test_an_opendocument_packed_again_has_the_same_content(documents, tmp_path):
    for suffix in (".odt", ".odp"):
        original = documents.files[suffix]
        assert same(original, repack(original, tmp_path / f"packed{suffix}", first="mimetype")), suffix


@pytest.mark.parametrize("field", ODF_META_LEFT_OUT)
def test_an_opendocument_with_one_save_field_changed_has_the_same_content(documents, tmp_path, field):
    original = documents.files[".odt"]
    changed = repack(original, tmp_path / "changed.odt", odf_meta(field, "2030-12-31"), first="mimetype")
    assert same(original, changed) and fingerprint(changed).left_out[field] == "2030-12-31"


@pytest.mark.parametrize("part", ODF_PARTS_LEFT_OUT)
def test_an_opendocument_with_other_settings_or_thumbnail_has_the_same_content(documents, tmp_path, part):
    original = documents.files[".odp"]
    changed = repack(original, tmp_path / "changed.odp",
                     lambda name, data: data + b"\n" if name == part else data, first="mimetype")
    assert same(original, changed) and fingerprint(changed).left_out[part] != fingerprint(original).left_out[part]


def test_an_opendocument_without_its_thumbnail_has_the_same_content(documents, tmp_path):
    original = documents.files[".odp"]
    path_key = "{urn:oasis:names:tc:opendocument:xmlns:manifest:1.0}full-path"

    def without(name, data):
        if name == "Thumbnails/thumbnail.png":
            return None
        if name == "META-INF/manifest.xml":
            return edit_part(name, lambda root: [root.remove(e) for e in list(root)
                                                 if e.get(path_key) == "Thumbnails/thumbnail.png"])(name, data)
        return data
    assert same(original, repack(original, tmp_path / "no thumbnail.odp", without, first="mimetype"))


@pytest.mark.parametrize("field", ["title", "initial-creator"])
def test_an_opendocument_with_another_title_or_first_author_is_different(documents, tmp_path, field):
    original = documents.files[".odt"]
    assert not same(original, repack(original, tmp_path / "changed.odt", odf_meta(field, "Someone"), first="mimetype"))


def test_an_opendocument_with_one_more_character_is_different(documents, tmp_path):
    original = documents.files[".odt"]
    changed = repack(original, tmp_path / "changed.odt",
                     lambda name, data: data.replace(b"Launch plan", b"Launch plans") if name == "content.xml"
                     else data, first="mimetype")
    assert not same(original, changed)


# --- EPUB, CBZ ----------------------------------------------------------------------------------------

def package_name(epub: Path) -> str:
    with zipfile.ZipFile(epub) as archive:
        return next(name for name in archive.namelist() if name.endswith(".opf"))


@pytest.mark.parametrize("field", EPUB_LEFT_OUT)
def test_an_epub_with_another_change_date_has_the_same_content(documents, tmp_path, field):
    original = documents.files[".epub"]

    def edit(root):
        metadata = next(c for c in root if local(c.tag) == "metadata")
        if field == "date":
            set_child(metadata, DC, "date", "2030-12-31")
        else:
            next(c for c in metadata if c.get("property") == field).text = "2030-12-31T00:00:00Z"
    changed = repack(original, tmp_path / "changed.epub", edit_part(package_name(original), edit), first="mimetype")
    assert same(original, changed) and field in fingerprint(changed).left_out


def test_an_epub_packed_again_has_the_same_content_and_one_with_other_words_does_not(documents, tmp_path):
    original = documents.files[".epub"]
    assert same(original, repack(original, tmp_path / "packed.epub", first="mimetype"))
    changed = repack(original, tmp_path / "changed.epub",
                     lambda name, data: data.replace(b"second quarter", b"third quarter") if name.endswith(".xhtml")
                     else data, first="mimetype")
    assert not same(original, changed)


def test_a_comic_packed_again_has_the_same_content_and_one_with_another_page_does_not(documents, tmp_path):
    original = documents.files[".cbz"]
    assert same(original, repack(original, tmp_path / "packed.cbz"))
    page = tmp_path / "page.png"
    Image.new("RGB", (40, 30), "black").save(page)
    changed = repack(original, tmp_path / "changed.cbz",
                     lambda name, data: page.read_bytes() if name == "002.png" else data)
    assert not same(original, changed)


# --- pictures -----------------------------------------------------------------------------------------

def picture() -> Image.Image:
    image = Image.new("RGB", (64, 48), "white")
    image.putpixel((10, 10), (200, 30, 30))
    return image


def test_a_png_compressed_again_or_with_other_text_and_resolution_has_the_same_content(tmp_path):
    picture().save(tmp_path / "a.png", compress_level=1)
    picture().save(tmp_path / "b.png", compress_level=9)
    info = PngInfo()
    info.add_text("Software", "Some editor")
    picture().save(tmp_path / "c.png", pnginfo=info, dpi=(300, 300))
    assert same(tmp_path / "a.png", tmp_path / "b.png") and same(tmp_path / "a.png", tmp_path / "c.png")
    assert {"Software", "dpi"} <= set(fingerprint(tmp_path / "c.png").left_out)


def test_a_jpeg_with_another_exif_date_has_the_same_content_and_another_orientation_does_not(tmp_path):
    picture().save(tmp_path / "photo.jpg", quality=95)

    def with_exif(name: str, date: bytes, orientation: int) -> Path:
        path = tmp_path / name
        shutil.copyfile(tmp_path / "photo.jpg", path)
        piexif.insert(piexif.dump({"0th": {piexif.ImageIFD.DateTime: date, piexif.ImageIFD.Orientation: orientation}}),
                      str(path))  # only the EXIF is replaced; the picture is not encoded again
        return path
    first = with_exif("a.jpg", b"2026:11:12 10:00:00", 1)
    assert same(first, with_exif("b.jpg", b"2030:12:31 23:59:59", 1)) and "exif" in fingerprint(first).left_out
    assert not same(first, with_exif("c.jpg", b"2026:11:12 10:00:00", 6))


def test_a_picture_with_one_pixel_changed_in_another_format_or_encoded_again_is_different(tmp_path):
    picture().save(tmp_path / "a.png")
    changed = picture()
    changed.putpixel((0, 0), (0, 0, 0))
    changed.save(tmp_path / "b.png")
    picture().save(tmp_path / "a.bmp")
    picture().save(tmp_path / "a.jpg", quality=95)
    Image.open(tmp_path / "a.jpg").save(tmp_path / "again.jpg", quality=70)
    assert not same(tmp_path / "a.png", tmp_path / "b.png")
    assert not same(tmp_path / "a.png", tmp_path / "a.bmp")
    assert not same(tmp_path / "a.jpg", tmp_path / "again.jpg")


def test_a_second_frame_or_a_frames_time_changed_is_different(tmp_path):
    frames = [picture(), Image.new("RGB", (64, 48), "black")]
    frames[0].save(tmp_path / "a.tiff", save_all=True, append_images=frames[1:])
    frames[0].save(tmp_path / "b.tiff", save_all=True, append_images=[Image.new("RGB", (64, 48), "gray")])
    frames[0].save(tmp_path / "a.gif", save_all=True, append_images=frames[1:], duration=[100, 200])
    frames[0].save(tmp_path / "b.gif", save_all=True, append_images=frames[1:], duration=[100, 300])
    assert not same(tmp_path / "a.tiff", tmp_path / "b.tiff") and not same(tmp_path / "a.gif", tmp_path / "b.gif")


def test_a_picture_that_cannot_be_read_has_a_note(documents):
    assert (fingerprint(documents.broken[".png"]).sha256, fingerprint(documents.broken[".png"]).note) == (
        None, "not a picture, or damaged")


# --- recordings ---------------------------------------------------------------------------------------

def test_a_recording_with_another_title_or_creation_time_has_the_same_content(samples, tmp_path):
    ffmpeg("-i", samples.video, "-map", "0", "-c", "copy", tmp_path / "copy.mp4")
    ffmpeg("-i", samples.video, "-map", "0", "-c", "copy", "-metadata", "title=Kick off, final",
           "-metadata", "creation_time=2030-12-31T23:59:59Z", tmp_path / "titled.mp4")
    assert same(tmp_path / "copy.mp4", tmp_path / "titled.mp4")
    assert {"title", "creation_time"} <= set(fingerprint(tmp_path / "titled.mp4").left_out)


def test_a_recording_in_another_container_encoded_again_or_without_its_sound_is_different(samples, tmp_path):
    ffmpeg("-i", samples.video, "-map", "0", "-c", "copy", tmp_path / "copy.mp4")
    ffmpeg("-i", samples.video, "-map", "0", "-c", "copy", tmp_path / "copy.mov")
    ffmpeg("-i", samples.video, "-c:v", "libx264", "-crf", "35", "-c:a", "copy", tmp_path / "again.mp4")
    ffmpeg("-i", samples.video, "-map", "0:v", "-c", "copy", tmp_path / "silent.mp4")
    for other in ("copy.mov", "again.mp4", "silent.mp4"):
        assert not same(tmp_path / "copy.mp4", tmp_path / other), other


def test_a_recording_that_cannot_be_read_has_a_note(samples):
    assert (fingerprint(samples.broken).sha256, fingerprint(samples.broken).note) == (
        None, "cannot be read as a recording")


# --- other files --------------------------------------------------------------------------------------

def test_a_text_file_is_compared_byte_for_byte(documents):
    found = fingerprint(documents.files[".txt"])
    assert (found.method, found.sha256, found.left_out) == ("bytes", sha256_of(documents.files[".txt"]), {})
