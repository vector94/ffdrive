"""Every property a file carries about itself, kept with its media details when it is scanned."""

import subprocess
import zipfile
from datetime import UTC, datetime

import pymupdf
from PIL import Image

from conftest import place_with
from decks import make_pptx
from ffdrive.core.msg import pack_minimal_msg
from ffdrive.storage.inventory import Inventory
from ffdrive.storage.large import MEDIA_INFO_VERSION, inspect_media
from ffdrive.storage.scan import scan_place


def test_a_pdf_keeps_its_whole_information_dictionary_with_its_dates_in_utc(tmp_path):
    path = tmp_path / "Roadmap.pdf"
    with pymupdf.open() as doc:
        doc.new_page()
        doc.set_metadata({"title": "Roadmap", "author": "Anna Berg", "subject": "Q1 plan", "keywords": "radio, 4490",
                          "creator": "Writer", "producer": "LibreOffice 7.6",
                          "creationDate": "D:20260115093000+01'00'", "modDate": "D:20260201120000Z"})
        doc.save(path)
    properties = inspect_media(path, "pdf")["properties"]
    assert {key: properties[key] for key in ("title", "author", "subject", "keywords", "creator", "producer")} == {
        "title": "Roadmap", "author": "Anna Berg", "subject": "Q1 plan", "keywords": "radio, 4490",
        "creator": "Writer", "producer": "LibreOffice 7.6"}
    assert (properties["creationDate"], properties["modDate"]) == ("2026-01-15T08:30:00+00:00",
                                                                   "2026-02-01T12:00:00+00:00")
    assert properties["format"].startswith("PDF")


def test_an_office_file_keeps_its_core_and_application_properties(tmp_path):
    deck = make_pptx(tmp_path / "Plan.pptx", [("Plan", ["One"], "")], title="Plan", author="Anna Berg",
                     subject="Q1", modified=datetime(2026, 2, 1, 12, 0, tzinfo=UTC))
    properties = inspect_media(deck, "pptx")["properties"]
    assert (properties["title"], properties["creator"], properties["subject"]) == ("Plan", "Anna Berg", "Q1")
    assert properties["modified"] == "2026-02-01T12:00:00Z"
    assert "Application" in properties  # from docProps/app.xml


def test_an_open_document_keeps_its_meta_and_statistics(tmp_path):
    path = tmp_path / "Notes.odt"
    meta = ('<office:document-meta xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
            'xmlns:meta="urn:oasis:names:tc:opendocument:xmlns:meta:1.0" xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<office:meta><dc:title>Site notes</dc:title><meta:initial-creator>Erik</meta:initial-creator>'
            '<meta:document-statistic meta:page-count="3" meta:word-count="250"/></office:meta>'
            '</office:document-meta>')
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        archive.writestr("meta.xml", meta)
    properties = inspect_media(path, "document")["properties"]
    assert (properties["title"], properties["initial-creator"]) == ("Site notes", "Erik")
    assert (properties["page-count"], properties["word-count"]) == (3, 250)


def test_a_picture_keeps_its_exif_but_never_where_it_was_taken(tmp_path):
    exif = Image.Exif()
    exif[0x010F], exif[0x0110], exif[0x0131] = "Canon", "EOS R6", "Lightroom"
    exif.get_ifd(0x8769)[0x9003] = "2026:01:15 10:00:00"
    exif.get_ifd(0x8825).update({1: "N", 2: (59.0, 19.0, 48.0), 3: "E", 4: (18.0, 4.0, 7.0)})
    path = tmp_path / "Site.jpg"
    Image.new("RGB", (8, 8)).save(path, exif=exif)
    properties = inspect_media(path, "image")["properties"]
    assert (properties["Make"], properties["Model"], properties["Software"]) == ("Canon", "EOS R6", "Lightroom")
    assert properties["DateTimeOriginal"] == "2026:01:15 10:00:00"
    assert not [key for key in properties if "GPS" in key.upper()]


def test_a_recording_keeps_its_container_streams_and_tags_but_never_where_it_was_filmed(tmp_path):
    path = tmp_path / "Kickoff.mkv"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=5",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-shortest", "-c:v", "mjpeg",
                    "-c:a", "pcm_s16le", "-metadata", "title=Q1 kickoff", "-metadata", "location=+59.3293+018.0686/",
                    str(path)], check=True)
    properties = inspect_media(path, "recording")["properties"]
    assert properties["tag.title"] == "Q1 kickoff"
    assert (properties["video.codec"], properties["audio.codec"], properties["audio.channels"]) == (
        "mjpeg", "pcm_s16le", 1)
    assert "matroska" in properties["format"].lower()
    assert not [key for key in properties if "location" in key.lower()]


def test_an_email_keeps_its_subject_sender_and_date(tmp_path):
    path = tmp_path / "Kickoff chat.msg"
    path.write_bytes(pack_minimal_msg("Kickoff chat", "Anna Berg", "Hello", modified=datetime(2026, 1, 15, 9, 0,
                                                                                              tzinfo=UTC)))
    properties = inspect_media(path, "document")["properties"]
    assert (properties["subject"], properties["sender"]) == ("Kickoff chat", "Anna Berg")
    assert properties["date"] == "2026-01-15T09:00:00+00:00"


def test_a_file_scanned_before_properties_were_kept_gets_them_at_the_next_scan(cat, tmp_path):
    deck = make_pptx(tmp_path / "Plan.pptx", [("Plan", ["One"], "")], title="Plan")
    team = place_with(tmp_path / "team", deck)
    scan_place(cat, team, name="Team site", kind="shared_site")
    [row] = Inventory(cat).files(("active",))
    cat.connection.execute("UPDATE contents SET media_info = '{\"v\": 1}' WHERE id = %s", (row.content_id,))
    scan_place(cat, team, name="Team site")
    [row] = Inventory(cat).files(("active",))
    assert row.media_info["v"] == MEDIA_INFO_VERSION
    assert row.media_info["properties"]["title"] == "Plan"
