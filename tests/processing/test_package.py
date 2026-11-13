import json
from pathlib import Path

import pytest
from PIL import Image

from ffdrive.core.models import LinkedSentence, ScreenKind, Sentence, SlideSpan
from ffdrive.processing.package import FOLDERS, PackageReport, build_level_a
from ffdrive.core.probe import MediaInfo


def test_manifest_points_to_pdf_pages_and_carries_new_pictures(cat, tmp_path):
    pdf = cat.add_source("pdf", Path("Roadmap.pdf"), 1000, "p" * 64); s1 = cat.add_slide(pdf, 1, "Launch plan", page_number=2)
    rec = cat.add_source("recording", Path("Kick off.mp4"), 1_000_000, "r" * 64)
    store = tmp_path / "store"; store.mkdir(); Image.new("RGB", (8, 8)).save(store / "x.webp", lossless=True)
    s2 = cat.add_slide(rec, 2, "Questions", image_path=store / "x.webp")
    cat.set_reading(s2, "Questions\nAny questions?", 0.1)  # the closer reading of a slide first seen in a recording
    Image.new("RGB", (8, 8)).save(store / "t.webp")
    cat.add_span(rec, SlideSpan(None, ScreenKind.SPEAKER_ONLY, 0, 10, thumbnail=store / "t.webp"))
    cat.add_span(rec, SlideSpan(s1, ScreenKind.SLIDE, 14, 24)); cat.add_span(rec, SlideSpan(s2, ScreenKind.SLIDE, 52, 60))
    cat.save_sentences(rec, [LinkedSentence(Sentence(15, 18, "The launch moves."), s1)])
    info = MediaInfo(Path("Kick off.mp4"), 60.0, 1_000_000, True, True, 0, "r")
    rep = build_level_a(cat, rec, info, tmp_path / "out")
    m = json.loads((rep.package_dir / "manifest.json").read_text())
    assert rep.package_dir.name == "Kick off.ffdrive" and m["level"] == "A" and m["source"]["name"] == "Kick off.mp4"
    by_id = {s["slide_id"]: s for s in m["slides"]}
    assert by_id[s1]["pdf"] == {"path": "Roadmap.pdf", "page": 2} and "image" not in by_id[s1]
    assert by_id[s2]["image"] == f"slides/{s2}.webp" and (rep.package_dir / "slides" / f"{s2}.webp").exists()
    assert (by_id[s2]["text"], by_id[s2]["read_text"]) == ("Questions", "Questions\nAny questions?")
    assert "read_text" not in by_id[s1]  # a PDF page has only its text layer
    assert by_id[s1]["spans"] == [[14.0, 24.0]]
    assert m["speaker_only"] == [{"start": 0.0, "end": 10.0, "thumbnail": "thumbnails/t.webp"}]
    assert (rep.package_dir / "thumbnails" / "t.webp").exists()
    assert m["sentences"] == [{"start": 15.0, "end": 18.0, "text": "The launch moves.",
                               "slide_id": s1, "unsure": False, "speaker": None}]
    assert rep.before_bytes == 1_000_000
    assert rep.after_bytes == sum(f.stat().st_size for f in rep.package_dir.rglob("*") if f.is_file())


def test_saved_share():
    assert PackageReport(Path("x"), 1000, 20).saved_share == pytest.approx(0.98)


def test_a_slide_first_seen_in_an_earlier_recording_travels_with_this_package_too(cat, tmp_path):
    store = tmp_path / "store"; store.mkdir(); Image.new("RGB", (8, 8)).save(store / "x.webp", lossless=True)
    first = cat.add_source("recording", Path("Kick off.mp4"), 1_000_000, "r1" * 32)
    s = cat.add_slide(first, 2, "Questions", image_path=store / "x.webp")
    second = cat.add_source("recording", Path("Follow up.mp4"), 2_000_000, "r2" * 32)
    cat.add_span(second, SlideSpan(s, ScreenKind.SLIDE, 0, 10))
    rep = build_level_a(cat, second, MediaInfo(Path("Follow up.mp4"), 10.0, 2_000_000, True, False, 0, "r2"),
                        tmp_path / "out")
    slide = json.loads((rep.package_dir / "manifest.json").read_text())["slides"][0]
    # clean-up may delete the earlier recording, so its picture must not live only there
    assert slide["image"] == f"slides/{s}.webp" and (rep.package_dir / "slides" / f"{s}.webp").exists()


def test_building_again_replaces_the_package(cat, tmp_path):
    rec = cat.add_source("recording", Path("Kick off.mp4"), 1_000_000, "r" * 64)
    info = MediaInfo(Path("Kick off.mp4"), 60.0, 1_000_000, True, True, 0, "r")
    stale = build_level_a(cat, rec, info, tmp_path / "out").package_dir / "slides" / "99.webp"
    stale.write_bytes(b"old picture")
    rep = build_level_a(cat, rec, info, tmp_path / "out")
    assert not stale.exists() and sorted(f.name for f in rep.package_dir.iterdir()) == [
        "chapters.vtt", "content.md", "figures", "manifest.json", "slides", "thumbnails", "transcript.vtt"]
    assert rep.after_bytes == sum(f.stat().st_size for f in rep.package_dir.iterdir() if f.is_file())


def test_a_recording_with_nothing_for_a_folder_still_has_it_empty(cat, tmp_path):
    rec = cat.add_source("recording", Path("call.m4a"), 500, "c" * 64)
    rep = build_level_a(cat, rec, MediaInfo(Path("call.m4a"), 30.0, 500, False, True, 0, "c" * 64), tmp_path / "out")
    assert sorted(p.name for p in rep.package_dir.iterdir()) == [
        "chapters.vtt", "content.md", "figures", "manifest.json", "slides", "thumbnails", "transcript.vtt"]
    assert all(not any((rep.package_dir / folder).iterdir()) for folder in FOLDERS)
    m = json.loads((rep.package_dir / "manifest.json").read_text())
    assert list(m) == ["level", "motion_warning", "source", "origins", "slides", "figures", "speaker_only",
                       "sentences"]
    assert m["source"] == {"name": "call.m4a", "path": "call.m4a", "kind": "recording", "size_bytes": 500,
                           "sha256": "c" * 64, "duration_s": 30.0, "pages": None, "modified_at": None}
    assert m["figures"] == []
