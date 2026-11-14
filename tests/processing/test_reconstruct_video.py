"""Tests for reconstructing a playable MP4 video from a recording package or from text + timing metadata alone."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fakes import speaking
from signing_in import signed_in
from ffdrive import cli
from ffdrive.core.catalogue import Catalogue
from ffdrive.core.models import LinkedSentence, ScreenKind, Sentence, SlideSpan
from ffdrive.core.probe import probe_media, sha256_of
from ffdrive.processing.recordings import process_recording
from ffdrive.processing.reconstruct_video import (
    VideoReconstructError,
    reconstruct_manifest_video,
    reconstruct_recording_video,
)
from ffdrive.web.app import create_app

LOCAL = "http://127.0.0.1"


@pytest.fixture
def need_ffmpeg():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("reconstruct_video tests require ffmpeg and ffprobe")


def _video_dims(path: Path) -> tuple[int, int]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    stream = json.loads(out)["streams"][0]
    return int(stream["width"]), int(stream["height"])


def _seed_short_recording(cat: Catalogue, tmp_path: Path, *, with_package: bool = True) -> tuple[int, Path, Path, Path]:
    """Create a fast 6-second processed recording in `cat` (and optional `.ffdrive` package + slide webp) so tests run in ~1s."""
    from PIL import Image

    data_dir = tmp_path / "data"
    out_dir = data_dir / "out"
    orig_video = tmp_path / "originals" / "Architecture_Sync.mp4"
    orig_video.parent.mkdir(parents=True, exist_ok=True)
    orig_video.write_bytes(b"placeholder-original-bytes")
    sha = sha256_of(orig_video)

    rec_id = cat.add_source("recording", orig_video, 25_000_000, sha)
    cat.log(rec_id, "r1", "check", "file", "25.0 MB, 00:06 long", {"duration_s": 6.0})

    slide1_id = cat.add_slide(
        rec_id,
        phash=101,
        text="Ericsson Cloud RAN Storage\n99% smaller archives\nFull cross-system deduplication",
        image_path=Path("slides/slide1.webp"),
    )
    big_ocr = "Detailed thermal telemetry and radio unit metrics. " * 90
    slide2_id = cat.add_slide(
        rec_id,
        phash=202,
        text=f"Deep Telemetry Appendix\n{big_ocr}",
        image_path=Path("slides/slide2.webp"),
    )

    cat.save_spans(
        rec_id,
        [
            SlideSpan(slide_id=None, kind=ScreenKind.SPEAKER_ONLY, start_s=0.0, end_s=1.5),
            SlideSpan(slide_id=slide1_id, kind=ScreenKind.SLIDE, start_s=1.5, end_s=4.0),
            SlideSpan(slide_id=slide2_id, kind=ScreenKind.SLIDE, start_s=4.0, end_s=6.0),
        ],
    )
    cat.save_sentences(
        rec_id,
        [
            LinkedSentence(Sentence(start_s=0.2, end_s=1.3, text="Good morning team.", speaker="Alice"), None),
            LinkedSentence(Sentence(start_s=1.6, end_s=3.8, text="Here is our storage optimization plan.", speaker="Alice"), slide1_id),
            LinkedSentence(Sentence(start_s=4.1, end_s=5.8, text="Even deleted videos can be reconstructed from metadata.", speaker="Bob"), slide2_id),
        ],
    )

    pkg_dir = out_dir / "Architecture_Sync.ffdrive"
    if with_package:
        (data_dir / "slides").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "slides").mkdir(parents=True, exist_ok=True)
        for sid, rel in ((slide1_id, "slides/slide1.webp"), (slide2_id, "slides/slide2.webp")):
            img = Image.new("RGB", (640, 360), (30, 64, 175))
            img.save(data_dir / rel, format="WEBP")
            img.save(pkg_dir / f"slides/{sid}.webp", format="WEBP")

        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                "-c:a", "libopus", "-b:a", "24k", str(pkg_dir / "audio.opus"),
            ],
            check=True,
        )
        manifest = {
            "format": "ffdrive/1",
            "level": "B",
            "audio": "audio.opus",
            "source": {
                "name": "Architecture_Sync.mp4",
                "kind": "recording",
                "sha256": sha,
                "size_bytes": 25_000_000,
                "duration_s": 6.0,
            },
            "slides": [
                {
                    "slide_id": slide1_id,
                    "text": "Ericsson Cloud RAN Storage\n99% smaller archives",
                    "image": f"slides/{slide1_id}.webp",
                    "spans": [[1.5, 4.0]],
                },
                {
                    "slide_id": slide2_id,
                    "text": f"Deep Telemetry Appendix\n{big_ocr}",
                    "image": f"slides/{slide2_id}.webp",
                    "spans": [[4.0, 6.0]],
                },
            ],
            "speaker_only": [{"start": 0.0, "end": 1.5, "thumbnail": None}],
            "sentences": [
                {"start": 0.2, "end": 1.3, "text": "Good morning team.", "speaker": "Alice"},
                {"start": 1.6, "end": 3.8, "text": "Here is our storage optimization plan.", "speaker": "Alice"},
                {"start": 4.1, "end": 5.8, "text": "Even deleted videos can be reconstructed.", "speaker": "Bob"},
            ],
        }
        (pkg_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        cat.set_package(rec_id, pkg_dir, 4096, level="B")

    return rec_id, data_dir, out_dir, orig_video


def test_package_and_disaster_recovery_metadata_only_reconstruction(cat, tmp_path, need_ffmpeg):
    rec_id, data_dir, out_dir, orig_video = _seed_short_recording(cat, tmp_path, with_package=True)

    # 1. With slides + audio.opus intact -> hybrid/package reconstruction uses kept opus audio and slide images.
    full_mp4 = tmp_path / "full.mp4"
    full_report = reconstruct_recording_video(cat, rec_id, full_mp4, data_dir=data_dir, out_dir=out_dir)
    assert full_report.audio_source == "original_opus"
    assert full_report.visual_source in ("slides", "mixed")
    info_full = probe_media(full_mp4)
    assert info_full.has_video and info_full.has_audio
    assert 5.4 <= (info_full.duration_s or 0.0) <= 6.6

    # 2. DISASTER SCENARIO: delete original .mp4, delete .ffdrive compressed package, AND delete data/slides!
    orig_video.unlink()
    shutil.rmtree(out_dir)
    shutil.rmtree(data_dir)

    recovered_mp4 = tmp_path / "recovered_from_db_metadata_only.mp4"
    meta_report = reconstruct_recording_video(cat, rec_id, recovered_mp4, data_dir=data_dir, out_dir=out_dir)
    assert meta_report.mode == "metadata_only"
    assert meta_report.visual_source == "metadata_cards"
    assert meta_report.audio_source in ("synthesized_tts", "silent")
    assert meta_report.sentences == 3

    info_meta = probe_media(recovered_mp4)
    assert info_meta.has_video and info_meta.has_audio and info_meta.subtitle_streams == 1
    assert _video_dims(recovered_mp4) == (1280, 720)
    assert 5.4 <= info_meta.duration_s <= 6.6


def test_standalone_manifest_cli_reconstructs_without_database_or_media_files(cat, tmp_path, need_ffmpeg):
    _, _, out_dir, orig_video = _seed_short_recording(cat, tmp_path, with_package=True)

    # Copy ONLY manifest.json into an empty folder; delete original video and package media, and point --db at a dead port!
    isolated = tmp_path / "lone_manifest_dir"
    isolated.mkdir()
    lone_manifest = isolated / "manifest.json"
    shutil.copy(out_dir / "Architecture_Sync.ffdrive" / "manifest.json", lone_manifest)
    orig_video.unlink()
    shutil.rmtree(out_dir)

    cli_mp4 = tmp_path / "cli_recovered.mp4"
    rc = cli.main([
        "--db", "postgresql://127.0.0.1:9/unreachable",
        "reconstruct-video",
        str(lone_manifest),
        "--out", str(cli_mp4),
    ])
    assert rc == 0
    assert list(isolated.iterdir()) == [lone_manifest]  # zero temp files left next to manifest.json
    probed = probe_media(cli_mp4)
    assert probed.has_video and probed.has_audio and probed.subtitle_streams == 1
    assert _video_dims(cli_mp4) == (1280, 720)


def test_web_endpoint_reconstructs_mp4_after_all_files_deleted_and_rejects_non_recordings(db, samples, tmp_path, need_ffmpeg):
    cat = Catalogue.open(db)
    try:
        rec_id, data_dir, out_dir, orig_video = _seed_short_recording(cat, tmp_path, with_package=True)
        from ffdrive.processing.pdfs import add_pdf
        add_pdf(cat, samples.pdf)
        pdf_id = next(s.id for s in cat.sources() if s.kind == "pdf")
    finally:
        cat.close()

    # Delete original video + compressed package + slide images to simulate total storage loss
    orig_video.unlink()
    shutil.rmtree(out_dir)
    shutil.rmtree(data_dir)

    app = create_app(data_dir=data_dir, out_dir=out_dir, engines=speaking())
    with TestClient(app, base_url=LOCAL) as client:
        signed_in(client)
        bad = client.get(f"/api/items/{pdf_id}/reconstruct.mp4")
        assert bad.status_code == 400

        resp = client.get(f"/api/items/{rec_id}/reconstruct.mp4?metadata_only=true")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "video/mp4"
        assert "Architecture_Sync-metadata-reconstructed.mp4" in resp.headers.get("content-disposition", "")

        saved = tmp_path / "downloaded.mp4"
        saved.write_bytes(resp.content)
        probed = probe_media(saved)
        assert probed.has_video and probed.has_audio and probed.subtitle_streams == 1
        assert _video_dims(saved) == (1280, 720)


def test_end_to_end_real_sample_recording_reconstruct(cat, samples, tmp_path, need_ffmpeg):
    data_dir = tmp_path / "data"
    out_dir = data_dir / "out"
    report = process_recording(samples.video, catalogue=cat, data_dir=data_dir, out_dir=out_dir, engines=speaking(), level="A")
    assert (report.package_dir / "manifest.json").is_file()

    # Reconstruct purely from manifest with --metadata-only
    out_mp4 = tmp_path / "sample_rebuilt.mp4"
    rebuilt = reconstruct_manifest_video(report.package_dir, out_mp4, metadata_only=True)
    assert rebuilt.mode == "metadata_only"
    assert out_mp4.stat().st_size > 1000
    assert probe_media(out_mp4).has_video


def test_non_recording_manifest_raises_clean_error(tmp_path):
    bad_manifest = tmp_path / "manifest.json"
    bad_manifest.write_text(json.dumps({"format": "ffdrive/1", "source": {"kind": "pdf", "name": "Deck.pdf"}}))
    with pytest.raises(VideoReconstructError, match="not a recording"):
        reconstruct_manifest_video(bad_manifest, tmp_path / "out.mp4")
