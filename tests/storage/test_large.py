import zipfile
from datetime import UTC, datetime

import pymupdf
from PIL import Image

from conftest import place_with
from ffdrive.cleanup import propose
from ffdrive.cleanup.propose import find_proposals
from ffdrive.core.models import Rules
from ffdrive.db.inventory import Inventory
from ffdrive.processing.documents import process_document
from ffdrive.storage import scan
from ffdrive.storage.large import LARGE_BYTES, MEDIA_INFO_VERSION, inspect_media, is_large
from ffdrive.storage.scan import scan_place

NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)


def test_is_large_checks_each_kind_against_its_threshold():
    assert is_large(LARGE_BYTES["recording"], "recording")
    assert not is_large(LARGE_BYTES["recording"] - 1, "recording")
    assert is_large(LARGE_BYTES["pdf"], "pdf")
    assert is_large(LARGE_BYTES["document"], "document")
    assert is_large(LARGE_BYTES["image"], "image")
    assert is_large(LARGE_BYTES["other"], "other")


def test_inspect_media_reads_recordings_images_pdfs_documents_and_damaged_files(samples, documents, locked_pdf, tmp_path):
    rec = inspect_media(samples.video, "recording")
    assert (rec["v"], rec["has_video"], rec["height"]) == (MEDIA_INFO_VERSION, True, 720)
    assert rec["width"] > 0 and rec["duration_s"] > 0

    audio = inspect_media(samples.audio_only, "recording")
    assert (audio["has_video"], audio["width"], audio["height"]) == (False, None, None)
    assert audio["audio_streams"] >= 1

    img_path = tmp_path / "chart.png"
    Image.new("RGB", (1920, 1080), "white").save(img_path)
    img = inspect_media(img_path, "image")
    assert img == {"v": MEDIA_INFO_VERSION, "width": 1920, "height": 1080, "frames": 1, "format": "PNG"}

    pdf_path = tmp_path / "illustrated.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    page.insert_image(pymupdf.Rect(20, 20, 420, 320), filename=str(img_path))
    doc.save(pdf_path)
    doc.close()
    pdf = inspect_media(pdf_path, "pdf")
    assert (pdf["pages"], pdf["image_count"], pdf["max_image_short_px"]) == (1, 1, 1080)
    assert pdf["image_bytes"] > 0 and len(pdf["pictures"]) == 1

    locked = inspect_media(locked_pdf, "pdf")
    assert locked == {"v": MEDIA_INFO_VERSION, "unreadable": "password-protected"}

    docx_with_media = tmp_path / "deck.pptx"
    with zipfile.ZipFile(docx_with_media, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("ppt/media/image1.png", img_path.read_bytes())
        archive.writestr("docProps/thumbnail.jpeg", b"thumb")
    zf = inspect_media(docx_with_media, "document")
    assert zf["media_count"] == 1 and zf["media_bytes"] > 0

    txt = tmp_path / "notes.txt"
    txt.write_text("minutes")
    assert inspect_media(txt, "document") == {"v": MEDIA_INFO_VERSION}

    broken = inspect_media(documents.broken[".png"], "image")
    assert "unreadable" in broken


def test_scan_records_media_info_once_per_content_and_backfills_missing_rows(cat, samples, tmp_path, monkeypatch):
    team = place_with(tmp_path / "team", samples.pdf, samples.pdf_copy, samples.video)
    inspected: list[str] = []
    real_inspect = inspect_media
    monkeypatch.setattr(scan, "inspect_media", lambda p, k: inspected.append(p.name) or real_inspect(p, k))

    scan_place(cat, team, name="Team site", kind="shared_site")
    # Roadmap.pdf and Roadmap (1).pdf share the same content_id, so media_info is inspected once for both.
    assert len(inspected) == 2

    inspected.clear()
    scan_place(cat, team, name="Team site")
    assert inspected == []  # unchanged files are not inspected again on rescan

    # Simulate a pre-007 row whose media_info is NULL: rescan backfills it without re-hashing.
    cat.connection.execute("UPDATE contents SET media_info = NULL")
    hashed: list[str] = []
    monkeypatch.setattr(scan, "sha256_of", lambda p: hashed.append(p.name) or b"")
    scan_place(cat, team, name="Team site")
    assert hashed == []
    assert all(f.media_info is not None for f in Inventory(cat).files())


def test_proposals_use_scanned_media_info_without_reprobing_disk_and_leave_large_documents_alone(
    cat, samples, documents, tmp_path, monkeypatch
):
    team = place_with(tmp_path / "team", samples.video, documents.files[".docx"])
    img_path = team / "poster.png"
    Image.new("RGB", (3840, 2160), "navy").save(img_path)
    scan_place(cat, team, name="Team site", kind="shared_site")
    process_document(team / "Report.docx", catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    inventory = Inventory(cat)
    for row in inventory.files(("active",)):
        inventory.set_importance(row.id, 0.2)  # a downgrade is proposed only for large files of low importance

    def forbidden(*_args, **_kwargs):
        raise AssertionError("find_proposals should read dimensions from scanned media_info, not disk")

    monkeypatch.setattr(propose, "video_size", forbidden)
    monkeypatch.setattr(propose, "picture_size", forbidden)
    monkeypatch.setattr(propose, "pdf_pictures", forbidden)

    found = {
        p.path.name: p
        for p in find_proposals(
            cat,
            NOW,
            Rules(large_bytes={"recording": 1, "image": 1, "pdf": 1, "document": 1, "other": 1}),
        )
    }
    assert (found["Kick off.mp4"].level, found["Kick off.mp4"].target) == ("C", 480)
    assert (found["poster.png"].level, found["poster.png"].target) == ("C", 1440)
    assert "Report.docx" not in found  # never replaced by its text and pictures alone (7.2, 11.3)
