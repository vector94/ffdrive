"""Tests for the Smart Slide Creator (`ffdrive.processing.slide_creator`)."""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.models import LinkedSentence, ScreenKind, Sentence, SlideSpan
from ffdrive.core.probe import sha256_of
from ffdrive.processing.decks import read_deck
from ffdrive.processing.slide_creator import (
    CreatedDeckReport,
    SlideCreationError,
    create_manifest_slides,
    create_recording_slides,
)


def _seed_pure_spoken_meeting(cat: Catalogue, tmp_path: Path) -> tuple[int, Path, Path, Path]:
    """Seed a pure spoken meeting (ZERO visual slides on screen) with multiple topics, pauses, filler, and metrics."""
    data_dir = tmp_path / "data"
    out_dir = data_dir / "out"
    video = tmp_path / "originals" / "Weekly_RAN_Standup.mp4"
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"spoken-only-placeholder")
    sha = sha256_of(video)

    rec_id = cat.add_source("recording", video, 18_500_000, sha)
    cat.log(rec_id, "run1", "check", "file", "18.5 MB, 02:35 long", {"duration_s": 155.0})

    cat.save_spans(
        rec_id,
        [
            SlideSpan(slide_id=None, kind=ScreenKind.SPEAKER_ONLY, start_s=0.0, end_s=75.0),
            SlideSpan(slide_id=None, kind=ScreenKind.BLANK, start_s=75.0, end_s=80.0),
            SlideSpan(slide_id=None, kind=ScreenKind.SPEAKER_ONLY, start_s=80.0, end_s=155.0),
        ],
    )

    utterances = [
        # Topic 1 (0s - 68s): Radio 4490 thermal & power optimization
        Sentence(0.5, 4.5, "Good morning everyone, um okay guys let's get started.", speaker="Alice"),
        Sentence(5.0, 18.0, "So basically we need to reduce Radio 4490 power draw by 18% before the Q3 launch.", speaker="Alice"),
        Sentence(19.0, 34.0, "Lab telemetry across 12 edge sites showed peak thermal load hitting 74°C under full traffic.", speaker="Bob"),
        Sentence(35.0, 52.0, "Enabling dynamic sleep scheduling cuts idle consumption by 42 kW and saves $120k annually.", speaker="Bob"),
        Sentence(53.0, 68.0, "Alice will finalize the firmware rollout plan for Tier-1 clusters by Friday.", speaker="Clara"),
        # 6.5s pause + explicit topic transition -> Topic 2 (74.5s - 152s): IEEE 802.3 fronthaul migration
        Sentence(74.5, 90.0, "Moving on to IEEE 802.3 fronthaul packet scheduling and fiber latency.", speaker="Clara"),
        Sentence(91.0, 108.0, "Um you know we measured p99 jitter dropping from 14 ms down to 1.8 ms on v2.4 switches.", speaker="Alice"),
        Sentence(109.0, 128.0, "We decided to migrate all remaining PostgreSQL audit pipelines to lossless compression.", speaker="Bob"),
        Sentence(129.5, 150.0, "Target deployment covers 99.4% of Nordic regional hubs before FY2026 freeze.", speaker="Clara"),
    ]
    cat.save_sentences(rec_id, [LinkedSentence(u, None) for u in utterances])

    pkg_dir = out_dir / "Weekly_RAN_Standup.ffdrive"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "level": "A",
        "motion_warning": False,
        "source": {
            "name": "Weekly_RAN_Standup.mp4",
            "path": str(video),
            "kind": "recording",
            "size_bytes": 18_500_000,
            "sha256": sha,
            "duration_s": 155.0,
        },
        "slides": [],
        "figures": [],
        "speaker_only": [
            {"start": 0.0, "end": 75.0, "thumbnail": None},
            {"start": 80.0, "end": 155.0, "thumbnail": None},
        ],
        "sentences": [
            {"start": u.start_s, "end": u.end_s, "text": u.text, "speaker": u.speaker, "slide_id": None, "unsure": False}
            for u in utterances
        ],
    }
    manifest_path = pkg_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    cat.set_package(rec_id, pkg_dir, manifest_path.stat().st_size, level="A")
    return rec_id, data_dir, out_dir, manifest_path


def _seed_hybrid_webp_recording(cat: Catalogue, tmp_path: Path) -> tuple[int, Path, Path, Path, Path]:
    """Seed a hybrid recording with WebP slides (including RGBA WebP), a revisited slide, and a slide-free discussion."""
    data_dir = tmp_path / "data"
    out_dir = data_dir / "out"
    slides_dir = data_dir / "slides"
    slides_dir.mkdir(parents=True, exist_ok=True)

    video = tmp_path / "originals" / "Cloud_RAN_Review.mp4"
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"hybrid-video-placeholder")
    sha = sha256_of(video)

    rec_id = cat.add_source("recording", video, 42_000_000, sha)
    cat.log(rec_id, "run2", "check", "file", "42.0 MB, 18:20 long", {"duration_s": 1100.0})

    webp1 = slides_dir / "slide_1.webp"
    Image.new("RGBA", (800, 450), (37, 99, 235, 240)).save(webp1, format="WEBP")
    slide1_id = cat.add_slide(
        rec_id,
        phash=0x1111,
        text="Cloud RAN Storage Architecture\n99% smaller recording packages\nCross-place SHA-256 deduplication",
        image_path=webp1,
        notes="Original deck note: verify cold-tier retention policy.",
    )

    webp2 = slides_dir / "slide_2.webp"
    Image.new("RGB", (960, 540), (15, 23, 42)).save(webp2, format="WEBP")
    dense_ocr = " Telemetry throughput remained deterministic at 25 Gbps across all 8 fronthaul ports." * 25
    slide2_id = cat.add_slide(
        rec_id,
        phash=0x2222,
        text=f"Fronthaul Link Benchmarks\n{dense_ocr}",
        image_path=webp2,
        notes="",
    )

    # Timeline:
    # - 01:35–05:00 & 05:00.5–10:00: consecutive Slide 1 spans (merged -> 01:35–10:00)
    # - 10:00–11:15: 75-second slide-free spoken Q&A discussion -> synthesized topic slide
    # - 11:15–16:00: Slide 2
    # - 16:00–18:20: brief revisit of Slide 1 with 1 sentence (<2 sentences -> folded into Slide 1: 01:35–10:00, 16:00–18:20!)
    cat.save_spans(
        rec_id,
        [
            SlideSpan(slide_id=None, kind=ScreenKind.SPEAKER_ONLY, start_s=0.0, end_s=95.0),
            SlideSpan(slide_id=slide1_id, kind=ScreenKind.SLIDE, start_s=95.0, end_s=300.0),
            SlideSpan(slide_id=slide1_id, kind=ScreenKind.SLIDE, start_s=300.5, end_s=600.0),
            SlideSpan(slide_id=None, kind=ScreenKind.SPEAKER_ONLY, start_s=600.0, end_s=675.0),
            SlideSpan(slide_id=slide2_id, kind=ScreenKind.SLIDE, start_s=675.0, end_s=960.0),
            SlideSpan(slide_id=slide1_id, kind=ScreenKind.SLIDE, start_s=960.0, end_s=1100.0),
        ],
    )

    linked = [
        LinkedSentence(Sentence(10.0, 24.0, "Um hello team, before pulling up the deck we agreed to freeze schema v3.2 by Monday.", speaker="Alice"), None),
        LinkedSentence(Sentence(28.0, 46.0, "Security audit cleared ISO 27001 controls with zero critical findings.", speaker="Bob"), None),
        LinkedSentence(Sentence(110.0, 130.0, "On this first architecture slide, Radio 4490 migration saves $240k in Q4.", speaker="Alice"), slide1_id),
        LinkedSentence(Sentence(320.0, 340.0, "We will also cut backup restore time from 45 mins down to 90 sec.", speaker="Bob"), slide1_id),
        LinkedSentence(Sentence(605.0, 625.0, "Quick open discussion without slides: let's target 99.95% SLA on regional failover.", speaker="Bob"), None),
        LinkedSentence(Sentence(630.0, 665.0, "Alice and Bob will ship automated chaos tests for IEEE 802.3 links next sprint.", speaker="Alice"), None),
        LinkedSentence(Sentence(700.0, 725.0, "Here are the 25 Gbps fronthaul benchmark numbers from Kista lab.", speaker="Alice"), slide2_id),
        LinkedSentence(Sentence(975.0, 990.0, "Jumping back briefly to Slide 1 to confirm the Q4 rollout owner.", speaker="Alice"), slide1_id),
    ]
    cat.save_sentences(rec_id, linked)

    pkg_dir = out_dir / "Cloud_RAN_Review.ffdrive"
    (pkg_dir / "slides").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(webp1, pkg_dir / f"slides/{slide1_id}.webp")
    shutil.copyfile(webp2, pkg_dir / f"slides/{slide2_id}.webp")

    manifest = {
        "level": "A",
        "motion_warning": False,
        "source": {
            "name": "Cloud_RAN_Review.mp4",
            "path": str(video),
            "kind": "recording",
            "size_bytes": 42_000_000,
            "sha256": sha,
            "duration_s": 1100.0,
        },
        "slides": [
            {
                "slide_id": slide1_id,
                "text": "Cloud RAN Storage Architecture\n99% smaller recording packages\nCross-place SHA-256 deduplication",
                "notes": "Original deck note: verify cold-tier retention policy.",
                "image": f"slides/{slide1_id}.webp",
                "spans": [[95.0, 300.0], [300.5, 600.0], [960.0, 1100.0]],
            },
            {
                "slide_id": slide2_id,
                "text": f"Fronthaul Link Benchmarks\n{dense_ocr}",
                "notes": "",
                "image": f"slides/{slide2_id}.webp",
                "spans": [[675.0, 960.0]],
            },
        ],
        "figures": [],
        "speaker_only": [
            {"start": 0.0, "end": 95.0, "thumbnail": None},
            {"start": 600.0, "end": 675.0, "thumbnail": None},
        ],
        "sentences": [
            {
                "start": ls.sentence.start_s,
                "end": ls.sentence.end_s,
                "text": ls.sentence.text,
                "speaker": ls.sentence.speaker,
                "slide_id": ls.slide_id,
                "unsure": ls.sentence.unsure,
            }
            for ls in linked
        ],
    }
    manifest_path = pkg_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    cat.set_package(rec_id, pkg_dir, 8192, level="A")
    return rec_id, data_dir, out_dir, video, manifest_path


def test_pure_spoken_meeting_zero_slides_generates_smart_pptx_and_pdf(cat, tmp_path):
    rec_id, data_dir, out_dir, _ = _seed_pure_spoken_meeting(cat, tmp_path)

    out_pptx = tmp_path / "exports" / "standup.pptx"
    t0 = time.perf_counter()
    report_pptx = create_recording_slides(cat, rec_id, out_pptx, data_dir=data_dir, out_dir=out_dir, fmt="pptx")
    elapsed_s = time.perf_counter() - t0

    assert isinstance(report_pptx, CreatedDeckReport)
    assert elapsed_s < 1.5
    assert report_pptx.output_path == out_pptx.resolve()
    assert report_pptx.format == "pptx"
    assert report_pptx.captured_slides == 0
    assert report_pptx.synthesized_slides == report_pptx.total_slides
    assert report_pptx.total_slides >= 4  # Title + >=2 smart topic chapters + Takeaways
    assert report_pptx.speakers == ("Alice", "Bob", "Clara")
    assert report_pptx.size_bytes == out_pptx.stat().st_size > 10_000

    # Verify ffdrive.processing.decks.read_deck reads every slide and speaker notes cleanly
    deck_slides, slide_size = read_deck(out_pptx)
    assert len(deck_slides) == report_pptx.total_slides
    assert slide_size == pytest.approx((960.0, 540.0), abs=0.5)

    # Slide 1: Executive Title & Overview
    s1 = deck_slides[0]
    assert s1.boxes[0].title is True
    assert "Weekly RAN Standup" in s1.boxes[0].text
    assert "02:35" in s1.text
    assert "Alice, Bob, Clara" in s1.text
    assert "EXECUTIVE OVERVIEW" in s1.text
    assert "[00:00–02:35]" in s1.notes

    # Content slides: smart topic titles (3–8 words, zero filler) + dense MMR bullets + rich speaker notes
    topic_slides = deck_slides[1:-1]
    assert len(topic_slides) >= 2
    combined_topic_text = "\n".join(ts.text for ts in topic_slides)
    assert "Radio 4490" in combined_topic_text or "18%" in combined_topic_text
    assert "IEEE 802.3" in combined_topic_text or "1.8 ms" in combined_topic_text

    for ts in topic_slides:
        assert ts.boxes[0].title is True
        headline = ts.boxes[0].text
        word_count = len(headline.split())
        assert 3 <= word_count <= 8, f"Expected 3-8 word headline, got {headline!r}"
        lowered_headline = headline.lower()
        for filler in ("um", "okay guys", "so basically", "good morning", "you know"):
            assert filler not in lowered_headline
        # Speaker notes must have [mm:ss–mm:ss] range and speaker-attributed transcript lines
        assert "–" in ts.notes and "[" in ts.notes
        assert any(sp in ts.notes for sp in ("Alice:", "Bob:", "Clara:"))

    # Final Slide: Key Takeaways, Metrics & Action Items
    last = deck_slides[-1]
    assert last.boxes[0].title is True
    assert "Key Takeaways" in last.boxes[0].text
    assert "KEY DECISIONS & ACTION ITEMS" in last.text
    assert "KEY FIGURES & ENTITIES MENTIONED" in last.text
    assert "CHAPTER TIMELINE" in last.text
    assert any(tok in last.text for tok in ("18%", "$120k", "Radio 4490", "IEEE 802.3"))

    # Also verify vector PDF deck generation for the same pure-spoken meeting
    out_pdf = tmp_path / "exports" / "standup.pdf"
    report_pdf = create_recording_slides(cat, rec_id, out_pdf, data_dir=data_dir, out_dir=out_dir, fmt="pdf")
    assert report_pdf.format == "pdf"
    assert report_pdf.captured_slides == 0
    assert report_pdf.total_slides == report_pptx.total_slides
    assert report_pdf.size_bytes == out_pdf.stat().st_size > 2_000

    with pymupdf.open(out_pdf) as doc:
        assert doc.page_count == report_pdf.total_slides
        assert len(doc.get_toc()) == report_pdf.total_slides
        for page in doc:
            assert (page.rect.width, page.rect.height) == (1280.0, 720.0)
        pdf_text = "\n".join(page.get_text() for page in doc)
        assert "Weekly RAN Standup" in pdf_text
        assert "EXECUTIVE OVERVIEW" in pdf_text
        assert "Key Takeaways, Metrics & Action Items" in pdf_text
        assert "•" in pdf_text and "–" in pdf_text


def test_webp_slides_converted_to_png_deduplicates_revisits_and_extracts_spoken_context(cat, tmp_path):
    rec_id, data_dir, out_dir, _, _ = _seed_hybrid_webp_recording(cat, tmp_path)

    out_pptx = tmp_path / "hybrid_with_images.pptx"
    report = create_recording_slides(
        cat, rec_id, out_pptx, data_dir=data_dir, out_dir=out_dir, fmt="pptx", include_images=True
    )

    # Slide 1 appeared across 3 spans (2 consecutive + 1 brief revisit after Slide 2), deduplicated into 1 slide!
    assert report.captured_slides == 2
    assert report.synthesized_slides >= 4  # Title + intro topic + mid-deck Q&A topic + Takeaways
    assert report.total_slides == report.captured_slides + report.synthesized_slides
    assert report.speakers == ("Alice", "Bob")

    deck_slides, _ = read_deck(out_pptx)
    assert len(deck_slides) == report.total_slides

    # Exactly 2 slides should contain embedded converted PNG figures from the WebP originals
    slides_with_figures = [s for s in deck_slides if len(s.figures) == 1]
    assert len(slides_with_figures) == 2

    # Verify Slide 1 merged consecutive spans AND folded the 16:00–18:20 revisit timestamps + notes + spoken context
    cap1 = next(s for s in deck_slides if "Cloud RAN Storage Architecture" in s.boxes[0].text)
    assert "01:35–10:00, 16:00–18:20" in cap1.text
    assert "KEY SPOKEN CONTEXT" in cap1.text
    assert "$240k" in cap1.text or "Radio 4490" in cap1.text
    assert "01:35–10:00, 16:00–18:20" in cap1.notes
    assert "Original deck note: verify cold-tier retention policy." in cap1.notes
    assert "Jumping back briefly to Slide 1" in cap1.notes

    # Verify include_images=False omits embedded pictures cleanly
    no_img_pptx = tmp_path / "hybrid_no_images.pptx"
    rep_no_img = create_recording_slides(
        cat, rec_id, no_img_pptx, data_dir=data_dir, out_dir=out_dir, fmt="pptx", include_images=False
    )
    assert rep_no_img.captured_slides == 2
    slides_no_img, _ = read_deck(no_img_pptx)
    assert all(len(s.figures) == 0 for s in slides_no_img)

    # Verify PDF with include_images=True embeds converted WebP visuals as crisp images
    out_pdf = tmp_path / "hybrid_with_images.pdf"
    rep_pdf = create_recording_slides(
        cat, rec_id, out_pdf, data_dir=data_dir, out_dir=out_dir, fmt="pdf", include_images=True
    )
    assert rep_pdf.captured_slides == 2
    with pymupdf.open(out_pdf) as doc:
        assert doc.page_count == rep_pdf.total_slides
        pages_with_images = sum(1 for page in doc if len(page.get_images()) >= 1)
        assert pages_with_images == 2

    # Verify create_manifest_slides also accepts a .ffdrive package folder directly and embeds its slides/*.webp
    pkg_dir = out_dir / "Cloud_RAN_Review.ffdrive"
    pkg_pptx = tmp_path / "from_pkg_dir.pptx"
    rep_pkg = create_manifest_slides(pkg_dir, pkg_pptx, fmt="pptx", include_images=True)
    assert rep_pkg.captured_slides == 2
    pkg_slides, _ = read_deck(pkg_pptx)
    assert sum(1 for s in pkg_slides if len(s.figures) == 1) == 2


def test_total_disaster_recovery_after_all_media_and_webp_files_deleted(cat, tmp_path):
    rec_id, data_dir, out_dir, orig_video, manifest_path = _seed_hybrid_webp_recording(cat, tmp_path)

    # Isolate a standalone copy of manifest.json, then wipe EVERY media file, WebP image, and package directory!
    lone_dir = tmp_path / "isolated_manifest_only"
    lone_dir.mkdir()
    lone_manifest = lone_dir / "manifest.json"
    shutil.copyfile(manifest_path, lone_manifest)

    orig_video.unlink()
    shutil.rmtree(data_dir)  # deletes both data_dir/slides/*.webp AND out_dir/*.ffdrive!

    # 1. Disaster recovery from PostgreSQL Catalogue metadata alone
    cat_pptx = tmp_path / "recovered" / "from_catalogue.pptx"
    cat_pdf = tmp_path / "recovered" / "from_catalogue.pdf"
    rep_cat_pptx = create_recording_slides(cat, rec_id, cat_pptx, data_dir=data_dir, out_dir=out_dir, fmt="pptx")
    rep_cat_pdf = create_recording_slides(cat, rec_id, cat_pdf, data_dir=data_dir, out_dir=out_dir, fmt="pdf")

    assert rep_cat_pptx.captured_slides == 2
    assert rep_cat_pptx.total_slides >= 5
    deck_from_cat, _ = read_deck(cat_pptx)
    assert len(deck_from_cat) == rep_cat_pptx.total_slides
    assert any("Cloud RAN Storage Architecture" in s.text for s in deck_from_cat)
    assert rep_cat_pdf.total_slides == rep_cat_pptx.total_slides

    # 2. Disaster recovery from standalone manifest.json alone (zero DB, zero WebP, zero audio/video)
    man_pptx = tmp_path / "recovered" / "from_manifest.pptx"
    man_pdf = tmp_path / "recovered" / "from_manifest.pdf"
    rep_man_pptx = create_manifest_slides(lone_manifest, man_pptx, fmt="pptx", include_images=True)
    rep_man_pdf = create_manifest_slides(lone_manifest, man_pdf, fmt="pdf", include_images=True)

    assert list(lone_dir.iterdir()) == [lone_manifest]  # atomic: zero temp files left in manifest folder
    assert not any(p.name.startswith(".") for p in man_pptx.parent.iterdir())  # zero staged temp files left behind
    assert rep_man_pptx.captured_slides == 2
    assert rep_man_pptx.total_slides == rep_cat_pptx.total_slides
    assert rep_man_pdf.total_slides == rep_man_pptx.total_slides

    deck_from_man, _ = read_deck(man_pptx)
    assert len(deck_from_man) == rep_man_pptx.total_slides
    with pymupdf.open(man_pdf) as doc:
        assert doc.page_count == rep_man_pdf.total_slides


def test_single_utterance_omits_takeaways_slide_and_invalid_inputs_raise_clean_error(cat, tmp_path):
    # Single utterance (<2 utterances and <2 slides) -> Title slide + 1 Topic slide, no Final Takeaways slide
    short_manifest = tmp_path / "short_manifest.json"
    short_manifest.write_text(
        json.dumps({
            "level": "A",
            "source": {"name": "Quick_Ping.mp4", "kind": "recording", "duration_s": 12.0},
            "slides": [],
            "speaker_only": [{"start": 0.0, "end": 12.0}],
            "sentences": [{"start": 1.0, "end": 8.0, "text": "Deploy hotfix v1.4 to production tonight.", "speaker": "Dana"}],
        }),
        encoding="utf-8",
    )
    out_short = tmp_path / "short.pptx"
    rep_short = create_manifest_slides(short_manifest, out_short, fmt="pptx")
    assert rep_short.total_slides == 2
    assert rep_short.captured_slides == 0
    assert rep_short.synthesized_slides == 2
    assert rep_short.speakers == ("Dana",)
    short_slides, _ = read_deck(out_short)
    assert all("Key Takeaways" not in s.boxes[0].text for s in short_slides)

    # Error cases: missing manifest, non-recording manifest, unsupported format, missing/non-recording catalogue id
    with pytest.raises(SlideCreationError, match="no manifest.json"):
        create_manifest_slides(tmp_path / "missing_dir", tmp_path / "x.pptx")

    bad_manifest = tmp_path / "pdf_manifest.json"
    bad_manifest.write_text(json.dumps({"source": {"name": "Spec.pdf", "kind": "pdf"}}), encoding="utf-8")
    with pytest.raises(SlideCreationError, match="not a recording"):
        create_manifest_slides(bad_manifest, tmp_path / "x.pptx")

    with pytest.raises(SlideCreationError, match="unsupported slide deck format"):
        create_manifest_slides(short_manifest, tmp_path / "x.key", fmt="key")  # type: ignore[arg-type]

    with pytest.raises(SlideCreationError, match="not in the catalogue"):
        create_recording_slides(cat, 999999, tmp_path / "x.pptx", data_dir=tmp_path, out_dir=tmp_path)

    pdf_file = tmp_path / "doc.pdf"
    pdf_file.write_bytes(b"%PDF-1.4")
    pdf_id = cat.add_source("pdf", pdf_file, 8, sha256_of(pdf_file))
    with pytest.raises(SlideCreationError, match="not a recording"):
        create_recording_slides(cat, pdf_id, tmp_path / "x.pptx", data_dir=tmp_path, out_dir=tmp_path)


def test_cli_create_slides_standalone_manifest_and_catalogue(cat, db, tmp_path):
    from ffdrive import cli

    rec_id, data_dir, out_dir, _, manifest_path = _seed_hybrid_webp_recording(cat, tmp_path)
    lone_dir = tmp_path / "cli_lone"
    lone_dir.mkdir()
    lone_manifest = lone_dir / "manifest.json"
    shutil.copyfile(manifest_path, lone_manifest)

    # 1. CLI without Postgres reachable, purely from standalone manifest.json
    cli_pptx = tmp_path / "cli_deck.pptx"
    rc1 = cli.main([
        "--db", "postgresql://127.0.0.1:9/unreachable",
        "create-slides",
        str(lone_manifest),
        "--out", str(cli_pptx),
    ])
    assert rc1 == 0
    deck_slides, _ = read_deck(cli_pptx)
    assert len(deck_slides) >= 4

    # 2. CLI against Catalogue recording ID, inferring .pdf from --out extension
    cli_pdf = tmp_path / "cli_deck.pdf"
    rc2 = cli.main([
        "--db", db,
        "--data", str(data_dir),
        "create-slides",
        str(rec_id),
        "--out", str(cli_pdf),
    ])
    assert rc2 == 0
    with pymupdf.open(cli_pdf) as doc:
        assert doc.page_count == len(deck_slides)


def test_web_slides_endpoint_serves_pptx_and_pdf_and_rejects_non_recordings(db, samples, tmp_path):
    from fastapi.testclient import TestClient

    from fakes import speaking
    from signing_in import signed_in
    from ffdrive.core.catalogue import Catalogue
    from ffdrive.processing.pdfs import add_pdf
    from ffdrive.web.app import create_app

    cat = Catalogue.open(db)
    try:
        rec_id, data_dir, out_dir, _ = _seed_pure_spoken_meeting(cat, tmp_path)
        add_pdf(cat, samples.pdf)
        pdf_id = next(s.id for s in cat.sources() if s.kind == "pdf")
    finally:
        cat.close()

    app = create_app(data_dir=data_dir, out_dir=out_dir, engines=speaking())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        signed_in(client)
        assert client.get(f"/api/items/{pdf_id}/slides").status_code == 400

        r_pptx = client.get(f"/api/items/{rec_id}/slides?format=pptx")
        assert r_pptx.status_code == 200
        assert "presentationml.presentation" in r_pptx.headers["content-type"]
        assert "Weekly_RAN_Standup-smart-slides.pptx" in r_pptx.headers.get("content-disposition", "")
        saved_pptx = tmp_path / "web.pptx"
        saved_pptx.write_bytes(r_pptx.content)
        slides, _ = read_deck(saved_pptx)
        assert len(slides) >= 4

        r_pdf = client.get(f"/api/items/{rec_id}/slides?format=pdf&metadata_only=true")
        assert r_pdf.status_code == 200
        assert r_pdf.headers["content-type"] == "application/pdf"
        saved_pdf = tmp_path / "web.pdf"
        saved_pdf.write_bytes(r_pdf.content)
        with pymupdf.open(saved_pdf) as doc:
            assert doc.page_count == len(slides)
