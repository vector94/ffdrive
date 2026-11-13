"""Clean deduplicated data export for AI & analytics teams (UC12: 12.1–12.4)."""

import hashlib
import json

from fastapi.testclient import TestClient

from conftest import place_with
from decks import REV_B, REV_C, make_deck
from fakes import speaking
from signing_in import signed_in
from ffdrive.cli import main as cli_main
from ffdrive.core.models import LinkedSentence, ScreenKind, Sentence, SlideSpan
from ffdrive.processing.pdfs import add_pdf
from ffdrive.search.export import build_clean_corpus, format_clean_export
from ffdrive.search.pieces import rebuild_pieces, refresh_superseded
from ffdrive.storage.inventory import Inventory
from ffdrive.storage.scan import scan_place
from ffdrive.web.app import create_app

LOCAL = "http://127.0.0.1"


def test_export_never_includes_restricted_places_or_restricted_newer_revisions(cat, tmp_path):
    rev_b = make_deck(tmp_path / "Architecture Rev B.pdf", REV_B)
    rev_c = make_deck(tmp_path / "Architecture Rev C.pdf", REV_C)
    hr_doc = make_deck(tmp_path / "Pay Scales.pdf", ["HR confidential", "Engineer grade 7 salary band"])

    open_dir = place_with(tmp_path / "open_site", rev_b)
    secret_dir = place_with(tmp_path / "secret_site", rev_c, hr_doc)

    scan_place(cat, open_dir, name="Open site", kind="shared_site")
    scan_place(cat, secret_dir, name="Secret site", kind="shared_site")
    Inventory(cat).set_place_access("Secret site", ["hr-only"])

    for pdf in (open_dir / rev_b.name, secret_dir / rev_c.name, secret_dir / hr_doc.name):
        add_pdf(cat, pdf)
    refresh_superseded(cat)

    # Guest ("*") sees Open site's Rev B only — never Pay Scales, and Rev C does NOT drop or supersede Rev B!
    guest_corpus = build_clean_corpus(cat, principals=frozenset({"*"}))
    assert [item.name for item in guest_corpus.items] == ["Architecture Rev B.pdf"]
    assert guest_corpus.summary.superseded_passages_skipped == 0
    guest_json = format_clean_export(guest_corpus, "json")
    assert "Pay Scales" not in guest_json
    assert "Secret site" not in guest_json
    assert "X9" in guest_json and "X10" not in guest_json

    # HR ("hr-only") may open both sites -> Rev C supersedes Rev B's changed/unchanged/removed slides!
    hr_corpus = build_clean_corpus(cat, principals=frozenset({"hr-only"}))
    hr_names = {item.name for item in hr_corpus.items}
    assert "Architecture Rev C.pdf" in hr_names
    assert "Pay Scales.pdf" in hr_names
    assert hr_corpus.summary.superseded_passages_skipped >= 1


def test_shared_slide_across_deck_and_recording_is_exported_once_with_spoken_words_linked(cat, tmp_path):
    deck_path = make_deck(
        tmp_path / "Radio Plan.pdf",
        [
            "Radio 4490 Architecture\nEricsson Internal Footer",
            "Thermal Envelope 85C\nEricsson Internal Footer",
            "Power Budget 115W\nEricsson Internal Footer",
        ],
    )
    team = place_with(tmp_path / "team", deck_path)
    mirror = place_with(tmp_path / "mirror", deck_path)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, mirror, name="Mirror site", kind="shared_site")
    cat.connection.execute("UPDATE files SET owner = 'alice', author = 'Dr. Lind', doc_number = '1/155 19-FGC 101 4490'")

    slide_ids = add_pdf(cat, team / deck_path.name)

    # Recording showing slide 2 while the speaker adds spoken context.
    talk_path = tmp_path / "Review Call.mp4"
    talk_path.write_bytes(b"fake video bytes")
    rec_id = cat.add_source(
        "recording", talk_path, talk_path.stat().st_size, hashlib.sha256(talk_path.read_bytes()).hexdigest()
    )
    cat.add_span(rec_id, SlideSpan(slide_ids[1], ScreenKind.SLIDE, 10.0, 25.0))
    cat.save_sentences(
        rec_id,
        [LinkedSentence(Sentence(12.0, 18.0, "In field trials we keep a five degree margin below 85C.", speaker="Anna"), slide_ids[1])],
    )
    rebuild_pieces(cat, rec_id)

    corpus = build_clean_corpus(cat, principals=frozenset({"*"}))
    # 2 copies of Radio Plan.pdf collapsed into 1 item -> deduplicated_file_copies == 1!
    assert corpus.summary.deduplicated_file_copies == 1
    # Slide 2 appears in both Radio Plan.pdf and Review Call.mp4 -> deduplicated_slide_uses == 1!
    assert corpus.summary.unique_slides == 3
    assert corpus.summary.deduplicated_slide_uses == 1

    # Template footer repeated across all 3 pages ("Ericsson Internal Footer") was stripped!
    for slide in corpus.slides:
        assert "Ericsson Internal Footer" not in slide.clean_text

    # In JSONL, the recording's passage references slide_ref == slide_ids[1], omits duplicate slide_text, and keeps spoken_text + speaker!
    lines = [json.loads(line) for line in format_clean_export(corpus, "jsonl").strip().splitlines()]
    rec_passages = [row for row in lines if row["type"] == "passage" and row["name"] == "Review Call.mp4"]
    assert len(rec_passages) == 1
    assert rec_passages[0]["slide_ref"] == slide_ids[1]
    assert rec_passages[0]["slide_text_omitted_duplicate"] is True
    assert rec_passages[0]["slide_text"] == ""
    assert "five degree margin" in rec_passages[0]["spoken_text"]
    assert rec_passages[0]["speaker"] == "Anna"

    deck_passages = [row for row in lines if row["type"] == "passage" and row["name"] == "Radio Plan.pdf"]
    assert deck_passages[0]["owners"] == ["alice"]
    assert deck_passages[0]["authors"] == ["Dr. Lind"]
    assert deck_passages[0]["doc_number"] == "1/155 19-FGC 101 4490"
    assert set(deck_passages[0]["places"]) == {"Mirror site", "Team site"}


def test_export_api_and_cli_support_markdown_and_jsonl(db, cat, tmp_path, capsys):
    deck_path = make_deck(tmp_path / "Roadmap.pdf", ["Title slide", "Quarter 2 milestone"])
    site = place_with(tmp_path / "site", deck_path)
    scan_place(cat, site, name="Team site", kind="shared_site")
    add_pdf(cat, site / deck_path.name)

    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "out", engines=speaking())
    with signed_in(TestClient(app, base_url=LOCAL)) as client:
        summary = client.get("/api/export/summary").json()
        assert summary["items"] == 1 and summary["passages"] == 2
        md = client.get("/api/export", params={"format": "markdown"})
        assert md.status_code == 200
        assert "attachment; filename=\"ffdrive-clean-data.md\"" in md.headers["content-disposition"]
        assert "# Clean Data Export (ffdrive)" in md.text
        assert "Quarter 2 milestone" in md.text

    out_file = tmp_path / "exported.jsonl"
    rc = cli_main(["--data", str(tmp_path / "data"), "export", "--format", "jsonl", "--out", str(out_file)])
    err = capsys.readouterr().err
    assert rc == 0 and out_file.is_file()
    assert "Exported 1 items, 2 passages" in err
