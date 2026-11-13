"""Clean deduplicated data export for AI & analytics teams (UC12: 12.1–12.4)."""

import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pymupdf

from fastapi.testclient import TestClient

from conftest import place_with
from decks import REV_B, REV_C, make_deck
from fakes import speaking
from signing_in import signed_in
from ffdrive.cli import main as cli_main
from ffdrive.core.models import LinkedSentence, ScreenKind, Sentence, SlideSpan
from ffdrive.processing.pdfs import add_pdf
from ffdrive.search.export import build_clean_corpus, format_clean_export, write_bundle
from ffdrive.search.pieces import rebuild_pieces, refresh_superseded
from ffdrive.storage.inventory import Inventory
from ffdrive.storage.relations import run_relations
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


# --- everything about each file, and the bundle with slides and sound -------------------------------------------------

def _deck_with_properties(path, pages, **properties):
    """A deck as make_deck draws it, carrying the properties given, such as title and subject."""
    drawn = make_deck(path.with_name(f"drawn {path.name}"), pages)
    with pymupdf.open(drawn) as doc:
        doc.set_metadata(properties)
        doc.save(path)
    drawn.unlink()
    return path


def test_every_item_carries_every_detail_ffdrive_knows(cat, tmp_path):
    rev_b = make_deck(tmp_path / "Architecture Rev B.pdf", REV_B)
    rev_c = _deck_with_properties(tmp_path / "Architecture Rev C.pdf", REV_C, title="Architecture",
                                  subject="Radio 4490", author="Dr. Lind")
    team = place_with(tmp_path / "team", rev_b, rev_c)
    scan_place(cat, team, name="Team site", kind="shared_site")
    for pdf in (team / rev_b.name, team / rev_c.name):
        add_pdf(cat, pdf)
    refresh_superseded(cat)
    run_relations(cat, datetime.now(UTC))

    corpus = build_clean_corpus(cat, principals=frozenset({"*"}), include_older_versions=True)
    lines = [json.loads(line) for line in format_clean_export(corpus, "jsonl").strip().splitlines()]
    items = {row["name"]: row for row in lines if row["type"] == "item"}
    assert set(items) == {"Architecture Rev B.pdf", "Architecture Rev C.pdf"}
    newer, older = items["Architecture Rev C.pdf"], items["Architecture Rev B.pdf"]
    assert (newer["title"], newer["properties"]["subject"], newer["properties"]["author"]) == (
        "Architecture", "Radio 4490", "Dr. Lind")
    assert (newer["size_bytes"], newer["media"]["pages"]) == (rev_c.stat().st_size, 3)
    assert newer["locations"][0]["path"].endswith("Architecture Rev C.pdf")
    assert newer["locations"][0]["modified_at"] is not None
    assert newer["access"] == ["*"]
    assert [v["name"] for v in newer["older_versions"]] == ["Architecture Rev B.pdf"]
    assert [v["name"] for v in older["newer_versions"]] == ["Architecture Rev C.pdf"]
    assert {(link["kind"], link["name"], link["direction"]) for link in newer["links"]} >= {
        ("version_of", "Architecture Rev B.pdf", "to")}
    assert ("version_of", "Architecture Rev C.pdf", "from") in {
        (link["kind"], link["name"], link["direction"]) for link in older["links"]}
    assert newer["audio"] is None and newer["figures"] == []  # a text-only export names no media


def _recording_sharing_a_slide(cat, tmp_path):
    """The deck Radio Plan.pdf in Team site, and the recording Review Call.mp4 showing its slide 2 while Anna speaks,
    with a package holding the speech as sound. Returns the deck's slide ids and the recording's id."""
    deck_path = make_deck(tmp_path / "Radio Plan.pdf", ["Radio 4490 Architecture", "Thermal Envelope 85C",
                                                        "Power Budget 115W"])
    team = place_with(tmp_path / "team", deck_path)
    scan_place(cat, team, name="Team site", kind="shared_site")
    slide_ids = add_pdf(cat, team / deck_path.name)
    talk_path = tmp_path / "Review Call.mp4"
    talk_path.write_bytes(b"fake video bytes")
    rec_id = cat.add_source(
        "recording", talk_path, talk_path.stat().st_size, hashlib.sha256(talk_path.read_bytes()).hexdigest())
    cat.add_span(rec_id, SlideSpan(slide_ids[1], ScreenKind.SLIDE, 10.0, 25.0))
    cat.save_sentences(rec_id, [LinkedSentence(Sentence(12.0, 18.0, "We keep a five degree margin below 85C.",
                                                        speaker="Anna"), slide_ids[1])])
    rebuild_pieces(cat, rec_id)
    package = tmp_path / "out" / "Review Call.ffdrive"
    package.mkdir(parents=True)
    (package / "audio.opus").write_bytes(b"OggS speech")
    (package / "transcript.vtt").write_text("WEBVTT\n\n00:00:12.000 --> 00:00:18.000\nWe keep a margin.\n")
    (package / "chapters.vtt").write_text("WEBVTT\n")
    cat.connection.execute("UPDATE contents SET package_uri = %s, package_bytes = 100 WHERE id = %s",
                           (str(package), rec_id))
    return slide_ids, rec_id


def test_a_bundle_holds_each_slide_picture_once_and_the_speech_its_passages_point_into(cat, tmp_path):
    slide_ids, rec_id = _recording_sharing_a_slide(cat, tmp_path)
    buffer = io.BytesIO()
    write_bundle(cat, buffer, data_dir=tmp_path / "data", principals=frozenset({"*"}))
    with zipfile.ZipFile(buffer) as bundle:
        names = set(bundle.namelist())
        lines = [json.loads(line) for line in bundle.read("corpus.jsonl").decode("utf-8").splitlines()]
        markdown = bundle.read("corpus.md").decode("utf-8")
        readme = bundle.read("README.md").decode("utf-8")
    assert {"README.md", "corpus.jsonl", "corpus.md"} <= names
    slides = {row["slide_id"]: row for row in lines if row["type"] == "slide"}
    assert set(slides) == set(slide_ids)  # the slide the recording shows too is there once
    assert sorted(row["image"] for row in slides.values()) == sorted(n for n in names if n.startswith("slides/"))
    assert {f"audio/{rec_id}.opus", f"transcripts/{rec_id}.vtt", f"transcripts/{rec_id}.chapters.vtt"} <= names
    items = {row["name"]: row for row in lines if row["type"] == "item"}
    assert (items["Review Call.mp4"]["audio"], items["Radio Plan.pdf"]["audio"]) == (f"audio/{rec_id}.opus", None)
    [spoken] = [row for row in lines if row["type"] == "passage" and row["name"] == "Review Call.mp4"]
    assert spoken["audio"] == {"file": f"audio/{rec_id}.opus", "start_s": spoken["start_s"], "end_s": spoken["end_s"]}
    assert f"![Slide {slide_ids[1]}](slides/" in markdown
    assert f"audio/{rec_id}.opus#t=" in markdown
    assert "corpus.jsonl" in readme and "slides/" in readme


def test_a_bundle_never_holds_the_pictures_of_what_the_viewer_may_not_open(cat, tmp_path):
    open_deck = make_deck(tmp_path / "Roadmap.pdf", ["Quarter 2 milestone"])
    secret_deck = make_deck(tmp_path / "Pay Scales.pdf", ["HR confidential", "Grade 7 salary band"])
    open_dir = place_with(tmp_path / "open", open_deck)
    secret_dir = place_with(tmp_path / "secret", secret_deck)
    scan_place(cat, open_dir, name="Open site", kind="shared_site")
    scan_place(cat, secret_dir, name="Secret site", kind="shared_site")
    Inventory(cat).set_place_access("Secret site", ["hr-only"])
    [open_slide] = add_pdf(cat, open_dir / open_deck.name)
    add_pdf(cat, secret_dir / secret_deck.name)
    buffer = io.BytesIO()
    write_bundle(cat, buffer, data_dir=tmp_path / "data", principals=frozenset({"*"}))
    with zipfile.ZipFile(buffer) as bundle:
        pictures = [name for name in bundle.namelist() if name.startswith(("slides/", "figures/", "audio/"))]
        everything = b"".join(bundle.read(name) for name in bundle.namelist() if name.endswith((".jsonl", ".md")))
    assert [Path(name).stem for name in pictures] == [str(open_slide)]
    assert b"Pay Scales" not in everything and b"salary" not in everything


def test_the_bundle_comes_as_a_zip_from_the_api_and_the_command_line(db, cat, tmp_path, capsys):
    deck_path = make_deck(tmp_path / "Roadmap.pdf", ["Title slide", "Quarter 2 milestone"])
    site = place_with(tmp_path / "site", deck_path)
    scan_place(cat, site, name="Team site", kind="shared_site")
    add_pdf(cat, site / deck_path.name)

    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "out", engines=speaking())
    with signed_in(TestClient(app, base_url=LOCAL)) as client:
        got = client.get("/api/export", params={"format": "bundle"})
    assert got.status_code == 200 and got.headers["content-type"] == "application/zip"
    assert 'filename="ffdrive-ai-data.zip"' in got.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(got.content)) as bundle:
        assert len([name for name in bundle.namelist() if name.startswith("slides/")]) == 2

    out_file = tmp_path / "ai-data.zip"
    rc = cli_main(["--data", str(tmp_path / "data"), "export", "--format", "bundle", "--out", str(out_file)])
    assert rc == 0 and zipfile.is_zipfile(out_file)
    assert cli_main(["--data", str(tmp_path / "data"), "export", "--format", "bundle"]) == 2
    assert "a bundle is a zip file: give --out FILE.zip" in capsys.readouterr().err
