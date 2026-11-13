from __future__ import annotations

import os
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from pptx import Presentation
from pptx.util import Inches

from ffdrive.core.msg import pack_minimal_msg
from ffdrive.processing.decks import add_pptx
from ffdrive.processing.documents import UnreadableDocumentError, process_document
from ffdrive.storage.inventory import Inventory
from ffdrive.storage.near_duplicates import find_near_duplicates
from ffdrive.storage.scan import scan_place


def _make_ericsson_pptx(
    path: Path,
    slides: list[tuple[str, str]],
    *,
    doc_description: str,
    footer_text: str,
    modified_iso: str,
) -> None:
    prs = Presentation()
    blank = prs.slide_layouts[6]
    for title, body in slides:
        slide = prs.slides.add_slide(blank)
        tbox = slide.shapes.add_textbox(Inches(0.8), Inches(0.6), Inches(8.0), Inches(1.0))
        tbox.text_frame.text = title
        bbox = slide.shapes.add_textbox(Inches(0.8), Inches(1.8), Inches(8.0), Inches(3.0))
        bbox.text_frame.text = body
        fbox = slide.shapes.add_textbox(Inches(0.8), Inches(6.6), Inches(8.5), Inches(0.5))
        fbox.text_frame.text = footer_text
    tmp = path.with_suffix(".raw.pptx")
    prs.save(str(tmp))

    # Inject exact OOXML core.xml with _x000d_ escaped description + modified date, mirroring Ericsson decks.
    with zipfile.ZipFile(tmp, "r") as zin, zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "docProps/core.xml":
                ns = {
                    "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
                    "dc": "http://purl.org/dc/elements/1.1/",
                    "dcterms": "http://purl.org/dc/terms/",
                    "xsi": "http://www.w3.org/2001/XMLSchema-instance",
                }
                for prefix, uri in ns.items():
                    ET.register_namespace(prefix, uri)
                root = ET.fromstring(data)
                desc = root.find("dc:description", ns)
                if desc is None:
                    desc = ET.SubElement(root, f"{{{ns['dc']}}}description")
                desc.text = doc_description
                mod = root.find("dcterms:modified", ns)
                if mod is None:
                    mod = ET.SubElement(
                        root,
                        f"{{{ns['dcterms']}}}modified",
                        {f"{{{ns['xsi']}}}type": "dcterms:W3CDTF"},
                    )
                mod.text = modified_iso
                data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            zout.writestr(item, data)
    tmp.unlink()


def test_pptx_ericsson_footer_and_description_revisions_order_reversed_final2_names(cat, tmp_path):
    folder = tmp_path / "decks"
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    folder.mkdir()

    base_slides = [
        ("Branch Network", "Commercial architecture overview for enterprise branches"),
        ("Service Automation", "Zero-touch provisioning across hybrid WAN links"),
        ("Security Posture", "Integrated firewall and policy enforcement"),
    ]
    rev_b = folder / "Branch Network_overview presentation_final.pptx"
    rev_a = folder / "Branch Network_overview presentation_final2.pptx"

    # As seen in real folders: _final2.pptx was saved 6 minutes AFTER _final.pptx, yet _final2 is Rev A (3 slides)
    # and _final is Rev B (4 slides)!
    _make_ericsson_pptx(
        rev_b,
        [*base_slides, ("Deployment Roadmap", "Global rollout milestones for Q3 and Q4")],
        doc_description="6/221 09-ABC 100 0001 Uen_x000d_  Rev B",
        footer_text="6/221 09-ABC 100 0001 Uen | B | 2023-03-29",
        modified_iso="2023-03-29T13:49:20Z",
    )
    _make_ericsson_pptx(
        rev_a,
        base_slides,
        doc_description="6/221 09-ABC 100 0001 Uen_x000d_  Rev A",
        footer_text="6/221 09-ABC 100 0001 Uen | A | 2023-03-29",
        modified_iso="2023-03-29T13:55:19Z",
    )
    os.utime(rev_b, (1680097760, 1680097760))
    os.utime(rev_a, (1680098119, 1680098119))

    scan_place(cat, folder, name="Brief", kind="shared_site")
    rows = {r.path.name: r for r in Inventory(cat).files(("active",))}
    assert rows[rev_a.name].doc_number == "6/221 09-ABC 100 0001"
    assert rows[rev_b.name].doc_number == "6/221 09-ABC 100 0001"
    assert rows[rev_a.name].revision == "A"
    assert rows[rev_b.name].revision == "B"

    add_pptx(cat, rev_a, data_dir=data_dir)
    add_pptx(cat, rev_b, data_dir=data_dir)

    pairs = find_near_duplicates(cat)
    assert len(pairs) == 1
    pair = pairs[0]
    assert pair.older_file.path == rev_a.resolve()
    assert pair.newer_file.path == rev_b.resolve()
    assert pair.older_revision == "A"
    assert pair.newer_revision == "B"
    assert pair.doc_number == "6/221 09-ABC 100 0001"
    assert pair.older_slides == 3
    assert pair.newer_slides == 4
    assert pair.shared_slides == 3
    assert pair.added_slides == 1
    assert "Rev A → Rev B" in pair.summary


def test_outlook_msg_chat_ingests_metadata_aligns_recording_timestamps_and_builds_searchable_pieces(cat, tmp_path):
    folder = tmp_path / "meeting"
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    folder.mkdir()

    # Sibling recording stamped 2023-03-29 15:35:03
    sibling_rec = folder / "Radio kickoff-20230329_153503-Meeting Recording.mp4"
    sibling_rec.write_bytes(b"placeholder")

    chat_body = (
        "Below are the chat links:\r\n"
        "[15:45] Erik Lindqvist\r\n"
        "Mötet börjar om fem minuter\r\n"
        "[16:51] Erik Lindqvist\r\n"
        "Slides from the antenna test are in the team folder\r\n"
    )
    msg_path = folder / "Kickoff chat with time stamps.msg"
    msg_path.write_bytes(
        pack_minimal_msg(
            "Kickoff chat with time stamps",
            "erik.lindqvist@example.com",
            chat_body,
            modified=datetime(2023, 3, 29, 16, 54, 3, tzinfo=UTC),
        )
    )

    scan_place(cat, folder, name="Hackathon folder", kind="shared_site")
    rows = {r.path.name: r for r in Inventory(cat).files(("active",))}
    msg_row = rows[msg_path.name]
    assert msg_row.author == "erik.lindqvist@example.com"
    assert msg_row.title == "Kickoff chat with time stamps"
    assert msg_row.date_source == "metadata"
    assert msg_row.doc_date == datetime(2023, 3, 29, 16, 54, 3, tzinfo=UTC)

    report = process_document(msg_path, catalogue=cat, data_dir=data_dir, out_dir=out_dir)
    assert report.pages >= 1
    pieces = cat.pieces_of(report.content_id)
    assert len(pieces) >= 1
    combined = "\n".join(p.resolved_text for p in pieces)
    assert "antenna test are in" in combined
    assert "+00:09:57" in combined
    assert "+01:15:57" in combined

    broken_msg = tmp_path / "corrupt.msg"
    broken_msg.write_bytes(b"not an ole2 file at all")
    with pytest.raises(UnreadableDocumentError):
        process_document(broken_msg, catalogue=cat, data_dir=data_dir, out_dir=out_dir)
