"""Tests for the sections video engine across sample layouts, build steps, overlays, demos, and edge cases."""

from __future__ import annotations

import gc
import hashlib
import json
from pathlib import Path
import subprocess

import cv2
import numpy as np
import pytest

from fakes import FakeSpeech
from ffdrive.cli import main as cli_main
from ffdrive.core.models import Sentence
from ffdrive.core.probe import UnreadableMediaError, probe_media, sha256_of
from ffdrive.core.settings import DEFAULT_ENGINES, Settings
from ffdrive.core.words import words_of
from ffdrive.engines import Engines
from ffdrive.engines.video.sections import create as create_sections
from ffdrive.engines.video.sections.detectors import (
    detect_faces_yunet,
    detect_scene_text_boxes,
    extract_camera_overlay_cards,
)
from ffdrive.engines.video.sections.engine import SectionsEngine
from ffdrive.engines.video.sections.session import VideoSession, decode_timeline_640
from ffdrive.engines.video.sections.timeline import compute_timeline_tensors
from ffdrive.processing.pdfs import add_pdf
from ffdrive.processing.recordings import process_recording


def _no_stashes(work_dir: Path) -> bool:
    return not work_dir.exists() or not list(work_dir.glob("_sections_frames*"))


def sections_engines(say=()) -> Engines:
    return Engines(Settings({**DEFAULT_ENGINES, "video": "sections"}, {}), speech=FakeSpeech(say))


def fake_transcriber(audio, progress):
    return [
        Sentence(15.0, 18.0, "The launch moves to the second quarter."),
        Sentence(53.0, 55.0, "Thank you, any questions?"),
    ]


def run_with_sections(cat, samples, tmp_path, recording, **kw):
    ids = add_pdf(cat, samples.pdf)
    rep = process_recording(
        recording,
        catalogue=cat,
        data_dir=tmp_path / "data",
        out_dir=tmp_path / "out",
        engines=kw.pop("engines", sections_engines(fake_transcriber)),
        **kw,
    )
    manifest = json.loads((rep.package_dir / "manifest.json").read_text(encoding="utf-8"))
    return cat, ids, rep, manifest


def _concat_segments(tmp_path: Path, prefix: str, frames_durs: list[tuple[np.ndarray, float]], fps: int = 10) -> Path:
    segs = []
    for idx, (img, dur) in enumerate(frames_durs):
        png = tmp_path / f"{prefix}_{idx}.png"
        mp4 = tmp_path / f"{prefix}_{idx}.mp4"
        cv2.imwrite(str(png), img)
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-loop", "1", "-framerate", str(fps), "-t", f"{dur:.3f}", "-i", str(png),
                "-c:v", "libx264", "-pix_fmt", "yuv420p", str(mp4),
            ],
            check=True,
            capture_output=True,
        )
        segs.append(mp4)
    concat = tmp_path / f"{prefix}_list.txt"
    concat.write_text("".join(f"file '{p.as_posix()}'\n" for p in segs), encoding="utf-8")
    out = tmp_path / f"{prefix}.mp4"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-y", "-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", str(out)],
        check=True,
        capture_output=True,
    )
    return out


def test_kick_off_matches_pdf_pages_and_logs_blank_and_progress(cat, samples, tmp_path):
    seen = []
    cat, ids, _, m = run_with_sections(
        cat,
        samples,
        tmp_path,
        samples.video,
        progress=lambda step, fraction=None, detail="": seen.append((step, fraction, detail)),
    )
    by_id = {s["slide_id"]: s for s in m["slides"]}
    assert set(ids) <= set(by_id)
    assert [[round(a), round(b)] for a, b in by_id[ids[1]]["spans"]] == [[14, 24], [44, 52]]
    assert len([s for s in m["slides"] if "image" in s]) == 1
    assert m["sentences"][0]["slide_id"] == ids[1]

    rec = cat.find_source_by_sha256(hashlib.sha256(samples.video.read_bytes()).hexdigest())
    entries = cat.last_run_log(rec)
    assert [(e.step, e.event) for e in entries][:3] == [("check", "file"), ("speech", "transcript"), ("slides", "area")]
    blank = [e for e in entries if e.event == "blank"]
    assert len(blank) == 1 and blank[0].message.startswith("00:10–00:14")

    fractions = [f for step, f, _ in seen if step == "slides" and f is not None]
    assert len(fractions) > 10 and fractions == sorted(fractions) and fractions[-1] == pytest.approx(1.0)
    assert any(detail.startswith("reading picture") for step, _, detail in seen if step == "slides")


def test_meeting_no_blank_faded_and_vfr_samples_match_pdf(cat, samples, tmp_path):
    ids = add_pdf(cat, samples.pdf)
    for idx, vid in enumerate((samples.meeting, samples.no_blank, samples.faded, samples.changes_only)):
        rep = process_recording(
            vid,
            catalogue=cat,
            data_dir=tmp_path / f"d{idx}",
            out_dir=tmp_path / f"o{idx}",
            engines=sections_engines(),
        )
        m = json.loads((rep.package_dir / "manifest.json").read_text(encoding="utf-8"))
        assert set(ids) <= {s["slide_id"] for s in m["slides"]}, f"missed PDF page on {vid.name}"


def test_clicked_past_and_short_last_slide_behave_cleanly(samples, tmp_path):
    engine = SectionsEngine()
    ocr = Engines().ocr

    for vid, expected_last in ((samples.clicked_past, "120"), (samples.short_last, "kickoff")):
        info = probe_media(vid)
        cap = engine.capture(
            vid,
            duration_s=info.duration_s,
            work=tmp_path / vid.stem,
            ocr=ocr,
            progress=lambda f, t: None,
            log=lambda e, m, d: None,
        )
        shown = list(cap.shown)
        assert shown and "kickoff" in words_of(shown[0].text or "")
        assert expected_last in words_of(shown[-1].text or "")


def test_editing_view_crops_framed_canvas_and_ignores_pointer_and_webcam(cat, samples, tmp_path):
    _, _, _, m = run_with_sections(cat, samples, tmp_path, samples.editing_view)
    assert [s["pdf"]["page"] for s in m["slides"] if "pdf" in s] == [1, 2, 3, 4]
    assert [s for s in m["slides"] if "image" in s] == []
    page3 = next(s for s in m["slides"] if s.get("pdf", {}).get("page") == 3)
    assert [[round(a), round(b)] for a, b in page3["spans"]] == [[24, 34], [52, 60]]


def test_continuous_motion_sets_motion_warning_and_cleans_stash(cat, tmp_path):
    clip = tmp_path / "Screen demo.mp4"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=10",
            "-t", "20", "-pix_fmt", "yuv420p", str(clip),
        ],
        check=True,
        capture_output=True,
    )
    rep = process_recording(
        clip,
        catalogue=cat,
        data_dir=tmp_path / "data",
        out_dir=tmp_path / "out",
        engines=sections_engines(),
    )
    rec_id = cat.find_source_by_sha256(sha256_of(clip))
    m = json.loads((rep.package_dir / "manifest.json").read_text(encoding="utf-8"))
    assert cat.package_meta(rec_id).motion_warning is True and m["motion_warning"] is True
    assert _no_stashes(tmp_path / "data" / "work" / str(rec_id))


def test_progressive_build_and_brief_occlusion_consolidate_into_one_slide(tmp_path):
    f1 = np.full((720, 1280, 3), 255, dtype=np.uint8)
    cv2.putText(f1, "Architecture Overview", (80, 160), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (0, 0, 0), 3)
    f2 = f1.copy()
    cv2.putText(f2, "1. Distributed consensus layer", (80, 300), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2)
    f_blank = np.zeros((720, 1280, 3), dtype=np.uint8)
    vid = _concat_segments(tmp_path, "build_occ", [(f1, 4), (f2, 4), (f_blank, 2), (f2, 5)])

    events = []
    cap = SectionsEngine().capture(
        vid,
        duration_s=15.0,
        work=tmp_path / "work",
        ocr=Engines().ocr,
        progress=lambda f, t: None,
        log=lambda e, m, d: events.append(e),
    )
    shown = list(cap.shown)
    assert len(shown) == 1
    assert shown[0].start_s <= 0.5 and shown[0].end_s >= 14.5
    assert "consensus" in words_of(shown[0].text or "")
    assert "joined" in events


def test_edge_cases_broken_audio_only_truncated_mdat_and_single_frame(samples, tmp_path):
    engine = SectionsEngine()
    ocr = Engines().ocr

    with pytest.raises(UnreadableMediaError):
        engine.capture(
            samples.broken, duration_s=10.0, work=tmp_path / "w1", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
        )
    assert _no_stashes(tmp_path / "w1")

    with pytest.raises(UnreadableMediaError):
        engine.capture(
            samples.audio_only,
            duration_s=60.0,
            work=tmp_path / "w2",
            ocr=ocr,
            progress=lambda *a: None,
            log=lambda *a: None,
        )
    assert _no_stashes(tmp_path / "w2")

    # Truncated +faststart MP4 (moov intact, mdat cut at 50%): must raise UnreadableMediaError and clean up stash
    fast_src = tmp_path / "fast_full.mp4"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15",
            "-t", "12", "-c:v", "libx264", "-g", "15", "-movflags", "+faststart", "-pix_fmt", "yuv420p", str(fast_src),
        ],
        check=True,
        capture_output=True,
    )
    raw = fast_src.read_bytes()
    trunc_mp4 = tmp_path / "fast_trunc.mp4"
    trunc_mp4.write_bytes(raw[: int(len(raw) * 0.50)])
    with pytest.raises(UnreadableMediaError):
        engine.capture(
            trunc_mp4, duration_s=12.0, work=tmp_path / "w_trunc", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
        )
    assert _no_stashes(tmp_path / "w_trunc")

    # Sub-32px strips must never trigger OpenCV dimension assertions
    tiny = np.full((20, 26, 3), 200, dtype=np.uint8)
    assert detect_faces_yunet(tiny) == []
    assert detect_scene_text_boxes(tiny) == []

    # Valid 1-frame (0.04 s) MP4 yields its single slide cleanly
    img = np.full((720, 1280, 3), 255, dtype=np.uint8)
    cv2.putText(img, "Single Frame Slide", (100, 300), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (0, 0, 0), 3)
    one_mp4 = _concat_segments(tmp_path, "one_fr", [(img, 0.04)], fps=25)
    cap = engine.capture(
        one_mp4, duration_s=0.04, work=tmp_path / "w_one", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
    )
    shown = list(cap.shown)
    assert len(shown) == 1 and "single" in words_of(shown[0].text or "")


def test_burned_in_bottom_captions_stay_one_slide_and_overlay_cards_are_indexed(cat, tmp_path):
    ocr = Engines().ocr
    base = np.full((720, 1280, 3), 255, dtype=np.uint8)
    cv2.putText(base, "Cloud RAN Deployment Plan", (90, 180), cv2.FONT_HERSHEY_SIMPLEX, 1.7, (0, 0, 0), 3)
    cv2.putText(base, "Target rollout: Q3 Karlskrona cluster", (90, 310), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (20, 20, 20), 2)

    cap_frames = []
    for cap_line in (
        "Welcome everyone to the deployment sync",
        "First let us review the cluster rollout",
        "Hardware delivery completed on schedule",
        "Integration tests passed in staging lab",
        "Next step is field verification tomorrow",
        "Please raise any blockers before Friday",
    ):
        fr = base.copy()
        cv2.rectangle(fr, (180, 645), (1100, 708), (20, 20, 20), -1)
        cv2.putText(fr, cap_line, (200, 688), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
        cap_frames.append((fr, 2.0))
    cap_vid = _concat_segments(tmp_path, "cap_slide", cap_frames)

    cap = SectionsEngine().capture(
        cap_vid, duration_s=12.0, work=tmp_path / "w_cap", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
    )
    shown = list(cap.shown)
    assert len(shown) == 1
    shown_words = set(words_of(shown[0].text or ""))
    assert "karlskrona" in shown_words
    assert shown_words.isdisjoint({"welcome", "staging", "blockers", "friday"})

    # Broadcast camera clip with natural optical texture + lower-third KPI card -> cropped & indexed into pieces
    rng = np.random.default_rng(7)
    card_frames = []
    for _ in range(4):
        noise = rng.integers(45, 145, size=(360, 640, 3), dtype=np.uint8)
        bg = cv2.GaussianBlur(noise, (5, 5), 1.3)
        cv2.rectangle(bg, (36, 236), (596, 336), (245, 245, 245), -1)
        cv2.putText(bg, "Dr. Anna Lindqvist", (56, 278), cv2.FONT_HERSHEY_SIMPLEX, 0.95, (10, 10, 10), 2)
        cv2.putText(bg, "Radio Unit 4490 Lead", (56, 318), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (20, 20, 20), 2)
        card_frames.append((bg, 2.5))
    broadcast_vid = _concat_segments(tmp_path, "townhall_card", card_frames)

    sess = VideoSession(broadcast_vid)
    try:
        frames, _, _ = decode_timeline_640(broadcast_vid, sess.width, sess.height, sess.duration_s, 2.0)
        tt = compute_timeline_tensors(frames, sess.keyframe_pts)
        cards = extract_camera_overlay_cards(sess, tt, 0.0, 10.0, ocr)
    finally:
        sess.close()
    assert cards and "4490" in words_of(cards[0][3])

    process_recording(
        broadcast_vid,
        catalogue=cat,
        data_dir=tmp_path / "d_spk",
        out_dir=tmp_path / "o_spk",
        engines=sections_engines([Sentence(2.0, 6.0, "Welcome to the quarterly update.")]),
    )
    rec_id = cat.find_source_by_sha256(sha256_of(broadcast_vid))
    pieces = cat.pieces_of(rec_id)
    assert any("lindqvist" in words_of(p.resolved_text) and "4490" in p.exact_codes for p in pieces)


def test_dark_canvas_builds_and_dark_framed_slides_preserve_clean_geometry(tmp_path):
    ocr = Engines().ocr
    # 1. Dark terminal progressive build (RGB 12,12,15): must not crop unevenly or break Step 3 build merge
    d1 = np.full((720, 1280, 3), (15, 12, 12), dtype=np.uint8)
    cv2.putText(d1, "kubectl get pods -n ran-du", (70, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (220, 240, 220), 2)
    d2 = d1.copy()
    cv2.putText(d2, "du-worker-01   1/1   Running   0   42m", (70, 260), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (200, 230, 255), 2)
    cv2.putText(d2, "du-worker-02   1/1   Running   0   42m", (70, 480), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (200, 230, 255), 2)
    dark_build = _concat_segments(tmp_path, "dark_term", [(d1, 4.5), (d2, 5.0)])
    shown_build = list(
        SectionsEngine().capture(
            dark_build, duration_s=9.5, work=tmp_path / "w_db", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
        ).shown
    )
    assert len(shown_build) == 1
    assert shown_build[0].picture.shape[:2] == (720, 1280)
    assert "running" in words_of(shown_build[0].text or "")

    # 2. Dark-theme framed slide inside bright/grey meeting chrome: crops out the meeting chrome
    chrome = np.full((720, 1280, 3), 55, dtype=np.uint8)
    cv2.putText(chrome, "Microsoft Teams Meeting Toolbar", (40, 42), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (230, 230, 230), 2)
    s1 = chrome.copy()
    cv2.rectangle(s1, (60, 70), (1020, 610), (18, 20, 24), -1)
    cv2.rectangle(s1, (60, 70), (1020, 610), (180, 180, 180), 2)
    cv2.putText(s1, "Zero Trust Architecture", (110, 210), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (240, 240, 240), 3)
    s2 = chrome.copy()
    cv2.rectangle(s2, (60, 70), (1020, 610), (18, 20, 24), -1)
    cv2.rectangle(s2, (60, 70), (1020, 610), (180, 180, 180), 2)
    cv2.putText(s2, "Packet Core Isolation", (110, 210), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (240, 240, 240), 3)
    dark_chrome = _concat_segments(tmp_path, "dark_chrome", [(s1, 4.5), (s2, 4.5)])
    shown_dc = list(
        SectionsEngine().capture(
            dark_chrome, duration_s=9.0, work=tmp_path / "w_dc", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
        ).shown
    )
    assert len(shown_dc) == 2
    assert shown_dc[0].picture.shape[1] < 1060 and "toolbar" not in words_of(shown_dc[0].text or "")


def test_large_split_speaker_and_rapid_slide_scrub_edge_cases(tmp_path):
    ocr = Engines().ocr
    rng = np.random.default_rng(19)

    # 1. Side-by-side 40% moving speaker column + 60% slide pane: both Slide 1 and Slide 2 are captured
    split_frames = []
    for slide_title in ("Spectrum Sharing Overview", "Uplink Carrier Aggregation"):
        for _ in range(9):
            fr = np.full((720, 1280, 3), 250, dtype=np.uint8)
            noise = cv2.GaussianBlur(rng.integers(40, 170, size=(720, 512, 3), dtype=np.uint8), (7, 7), 1.5)
            fr[:, :512] = noise
            cv2.putText(fr, slide_title, (560, 220), cv2.FONT_HERSHEY_SIMPLEX, 1.35, (15, 15, 15), 3)
            cv2.putText(fr, "3GPP Release 18 deployment", (560, 340), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (30, 30, 30), 2)
            split_frames.append((fr, 0.5))
    split_vid = _concat_segments(tmp_path, "split_40", split_frames)
    shown_split = list(
        SectionsEngine().capture(
            split_vid, duration_s=9.0, work=tmp_path / "w_sp", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
        ).shown
    )
    texts = [words_of(s.text or "") for s in shown_split if s.kind == "slide"]
    assert any("spectrum" in t for t in texts) and any("uplink" in t for t in texts)

    # 2. Rapid 0.75 s slide scrubbing between two settled slides: scrubbed slides are dropped, settled slides kept
    def make_slide(title: str) -> np.ndarray:
        im = np.full((720, 1280, 3), 255, dtype=np.uint8)
        cv2.putText(im, title, (90, 260), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (10, 10, 10), 3)
        return im

    scrub_seq = [(make_slide("Opening Agenda Slide"), 5.0)]
    for k in range(8):
        scrub_seq.append((make_slide(f"Scrubbed Transient Page {k + 1}"), 0.75))
    scrub_seq.append((make_slide("Closing Summary Slide"), 5.0))
    scrub_vid = _concat_segments(tmp_path, "rapid_scrub", scrub_seq)
    shown_scrub = list(
        SectionsEngine().capture(
            scrub_vid, duration_s=16.0, work=tmp_path / "w_sc", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
        ).shown
    )
    scrub_words = [words_of(s.text or "") for s in shown_scrub]
    assert len(shown_scrub) == 2
    assert "opening" in scrub_words[0] and "closing" in scrub_words[1]
    assert all("transient" not in w for w in scrub_words)


def test_truncated_faststart_recording_fails_cleanly_in_pipeline_and_cli_without_orphan_rows(
    cat, tmp_path, capsys, monkeypatch
):
    fast_src = tmp_path / "half_copied_src.mp4"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15",
            "-t", "12", "-c:v", "libx264", "-g", "15", "-movflags", "+faststart", "-pix_fmt", "yuv420p", str(fast_src),
        ],
        check=True,
        capture_output=True,
    )
    raw = fast_src.read_bytes()
    trunc_mp4 = tmp_path / "half_copied.mp4"
    trunc_mp4.write_bytes(raw[: int(len(raw) * 0.45)])

    with pytest.raises(UnreadableMediaError):
        process_recording(
            trunc_mp4,
            catalogue=cat,
            data_dir=tmp_path / "data",
            out_dir=tmp_path / "out",
            engines=sections_engines(),
        )
    assert cat.sources() == []
    assert not (tmp_path / "data" / "work").exists() or list((tmp_path / "data" / "work").iterdir()) == []

    cfg = tmp_path / "sections_settings.toml"
    cfg.write_text('[engines]\nvideo = "sections"\n', encoding="utf-8")
    monkeypatch.setenv("FFDRIVE_SETTINGS", str(cfg))
    code = cli_main(["--data", str(tmp_path / "d2"), "process", str(trunc_mp4), "--out", str(tmp_path / "o2")])
    assert code == 2
    assert "cannot open" in capsys.readouterr().err
    assert cat.sources() == []


def test_uniterated_capture_and_option_validation_and_wheel_packaging(tmp_path):
    img = np.full((720, 1280, 3), 255, dtype=np.uint8)
    cv2.putText(img, "Stash Finalizer Slide", (90, 260), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (10, 10, 10), 3)
    vid = _concat_segments(tmp_path, "uniter", [(img, 4.0)])
    work = tmp_path / "work_uniter"
    cap = SectionsEngine().capture(
        vid, duration_s=4.0, work=work, ocr=Engines().ocr, progress=lambda *a: None, log=lambda *a: None
    )
    assert list(work.glob("_sections_frames*"))  # stash exists until consumed or finalized
    del cap
    gc.collect()
    assert _no_stashes(work)

    for bad in (0, -1.5, True, float("nan"), float("inf"), "fast"):
        with pytest.raises(ValueError, match="min_stretch_s"):
            create_sections({"min_stretch_s": bad})
    assert isinstance(create_sections({"min_stretch_s": 2.5}), SectionsEngine)

    import importlib.resources
    import shutil
    import tomllib
    import zipfile

    root = Path(__file__).resolve().parents[4]
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert "src/ffdrive/engines/video/sections/models/*.onnx" in (
        pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["artifacts"]
    )
    assert importlib.resources.files("ffdrive.engines.video.sections").joinpath(
        "models/face_detection_yunet_2023mar.onnx"
    ).is_file()
    if shutil.which("uv"):
        dist_dir = tmp_path / "dist"
        subprocess.run(
            ["uv", "build", "--wheel", "--offline", "--out-dir", str(dist_dir)],
            cwd=root,
            check=True,
            capture_output=True,
        )
        whl = next(dist_dir.glob("*.whl"))
        with zipfile.ZipFile(whl) as zf:
            onnx_files = [n for n in zf.namelist() if n.endswith(".onnx")]
        # the sections face model ships in the wheel (other engines may ship their own models beside it)
        assert "ffdrive/engines/video/sections/models/face_detection_yunet_2023mar.onnx" in onnx_files


def test_rotated_portrait_odd_dimensions_and_nonzero_start_time_mpegts(tmp_path):
    ocr = Engines().ocr

    # 1. Landscape bitstream (640x360) carrying 90-deg display rotation metadata so display is 360x640 upright
    portrait_upright = np.full((640, 360, 3), 255, dtype=np.uint8)
    cv2.putText(portrait_upright, "ROTATED", (45, 260), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (10, 10, 10), 3)
    cv2.putText(portrait_upright, "SLIDE", (75, 340), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (10, 10, 10), 3)
    # Rotating 90 deg clockwise into the raw bitstream + tagging display_rotation=-90 (or displaymatrix 90)
    raw_landscape = cv2.rotate(portrait_upright, cv2.ROTATE_90_CLOCKWISE)
    rot_png = tmp_path / "rot_raw.png"
    cv2.imwrite(str(rot_png), raw_landscape)
    rot_mp4 = tmp_path / "rotated_portrait.mp4"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-display_rotation:v:0", "90",
            "-loop", "1", "-framerate", "10", "-t", "4", "-i", str(rot_png),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(rot_mp4),
        ],
        check=True,
        capture_output=True,
    )
    with VideoSession(rot_mp4) as sess:
        assert (sess.width, sess.height) == (360, 640)
    shown_rot = list(
        SectionsEngine().capture(
            rot_mp4, duration_s=4.0, work=tmp_path / "w_rot", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
        ).shown
    )
    assert shown_rot and shown_rot[0].picture.shape[0] > shown_rot[0].picture.shape[1]
    assert "rotated" in words_of(shown_rot[0].text or "")

    # 2. Odd canvas dimensions (853x481 in H.264 yuv444p) + MPEG-TS with non-zero start_time (~101.4s)
    odd_img = np.full((481, 853, 3), 255, dtype=np.uint8)
    cv2.putText(odd_img, "Odd Geometry Slide", (70, 240), cv2.FONT_HERSHEY_SIMPLEX, 1.7, (10, 10, 10), 3)
    odd_png = tmp_path / "odd.png"
    cv2.imwrite(str(odd_png), odd_img)
    odd_ts = tmp_path / "odd_offset.ts"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-loop", "1", "-framerate", "10", "-t", "5", "-i", str(odd_png),
            "-c:v", "libx264", "-pix_fmt", "yuv444p", "-output_ts_offset", "101.4", str(odd_ts),
        ],
        check=True,
        capture_output=True,
    )
    with VideoSession(odd_ts) as sess:
        assert (sess.width, sess.height) == (853, 481)
        gw, pts = sess.gray_window(1.0, 2.5, 320, 180)
        assert len(gw) >= 10 and len(gw) == len(pts)
        assert 0.5 <= pts[0] <= 1.6
    shown_odd = list(
        SectionsEngine().capture(
            odd_ts, duration_s=5.0, work=tmp_path / "w_odd", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
        ).shown
    )
    assert len(shown_odd) == 1 and "geometry" in words_of(shown_odd[0].text or "")


def test_repeated_camera_overlay_card_separated_by_speaker_keeps_separate_windows(tmp_path):
    ocr = Engines().ocr
    rng = np.random.default_rng(23)

    def make_bg() -> np.ndarray:
        return cv2.GaussianBlur(rng.integers(45, 145, size=(360, 640, 3), dtype=np.uint8), (5, 5), 1.3)

    def add_card(im: np.ndarray) -> np.ndarray:
        out = im.copy()
        cv2.rectangle(out, (36, 236), (596, 336), (245, 245, 245), -1)
        cv2.putText(out, "Dr. Erik Lindholm", (56, 278), cv2.FONT_HERSHEY_SIMPLEX, 0.95, (10, 10, 10), 2)
        cv2.putText(out, "Core Network 5510", (56, 318), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (20, 20, 20), 2)
        return out

    seq = (
        [(add_card(make_bg()), 1.0) for _ in range(6)]    # 0..6s: card shown
        + [(make_bg(), 1.0) for _ in range(8)]            # 6..14s: plain speaker (no card)
        + [(add_card(make_bg()), 1.0) for _ in range(6)]  # 14..20s: same card shown again
    )
    vid = _concat_segments(tmp_path, "card_gap_card", seq)
    with VideoSession(vid) as sess:
        frames, _, _ = decode_timeline_640(vid, sess.width, sess.height, sess.duration_s, 2.0)
        tt = compute_timeline_tensors(frames, sess.keyframe_pts)
        cards = extract_camera_overlay_cards(sess, tt, 0.0, 20.0, ocr)
    assert len(cards) == 2
    assert cards[0][1] <= 7.0 and cards[1][0] >= 13.0
    assert all("5510" in words_of(c[3]) for c in cards)


def test_sections_never_loads_pyav_or_onnxruntime(samples, tmp_path):
    import sys

    code = (
        "import sys; "
        "sys.modules.update({'av': None, 'onnxruntime': None}); "
        "from pathlib import Path; "
        "from ffdrive.engines import Engines; "
        "from ffdrive.engines.video.sections.engine import SectionsEngine; "
        f"cap = SectionsEngine().capture(Path({str(samples.no_blank)!r}), duration_s=60.0, "
        f"work=Path({str(tmp_path / 'w_deps')!r}), ocr=Engines().ocr, "
        "progress=lambda *a: None, log=lambda *a: None); "
        "shown = list(cap.shown); "
        "assert len(shown) >= 4"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_layout_cut_peak_timing_and_multi_click_gap_recovery(tmp_path):
    from ffdrive.engines.video.sections.area import split_static_by_structural_edges

    # 1. Step change in outer chrome at step 18 must split at step 18 (not 4 steps early on the median rising edge)
    frames = np.full((34, 360, 640), 240, dtype=np.uint8)
    frames[18:] = 25
    frames[:, 70:290, 90:550] = 245
    blanks = np.zeros(34, dtype=bool)
    assert split_static_by_structural_edges(frames, blanks, 0, 34) == [(0, 18), (18, 34)]

    # 2. A 2.5 s settled slide inside a >= 5.0 s multi-click transition is recovered, while < 2.0 s clicks stay ignored
    def slide_img(title: str) -> np.ndarray:
        im = np.full((720, 1280, 3), 255, dtype=np.uint8)
        cv2.putText(im, title, (90, 260), cv2.FONT_HERSHEY_SIMPLEX, 1.7, (10, 10, 10), 3)
        cv2.putText(im, "Distributed cluster consensus protocol", (90, 360), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (25, 25, 25), 2)
        return im

    seq = [
        (slide_img("Phase Alpha Architecture"), 5.0),
        (slide_img("Transient Scrubbed Page"), 1.0),
        (slide_img("Phase Beta Replication"), 2.5),
        (slide_img("Transient Scrubbed Two"), 1.5),
        (slide_img("Phase Gamma Evaluation"), 5.0),
    ]
    vid = _concat_segments(tmp_path, "multi_click_gap", seq)
    shown = list(
        SectionsEngine().capture(
            vid, duration_s=15.0, work=tmp_path / "w_gap", ocr=Engines().ocr, progress=lambda *a: None, log=lambda *a: None
        ).shown
    )
    all_words = [set(words_of(s.text or "")) for s in shown if s.kind == "slide"]
    assert any("alpha" in w for w in all_words)
    assert any("beta" in w for w in all_words)
    assert any("gamma" in w for w in all_words)
    assert all("transient" not in w for w in all_words)


def test_matching_value_error_propagates_without_deleting_new_recording_entry(cat, samples, tmp_path, monkeypatch):
    # A bug raising ValueError inside slide matching must surface directly (never masked as UnreadableMediaError)
    # and must NOT delete the newly added recording's catalogue entry.
    import ffdrive.processing.recordings as rec_mod

    def _boom(*args, **kwargs):
        raise ValueError("synthetic matching bug")

    monkeypatch.setattr(rec_mod, "find_or_add_slide", _boom)
    with pytest.raises(ValueError, match="synthetic matching bug"):
        process_recording(
            samples.no_blank,
            catalogue=cat,
            data_dir=tmp_path / "data",
            out_dir=tmp_path / "out",
            engines=sections_engines(),
        )
    assert cat.find_source_by_sha256(sha256_of(samples.no_blank)) is not None


def test_windowed_isoluminant_banner_and_edge_swoosh_preserve_whole_slide(tmp_path):
    rng = np.random.default_rng(31)

    def make_slide(n: int, code: str) -> np.ndarray:
        img = np.full((720, 1280, 3), 250, np.uint8)
        # Decorative curved grey swoosh near the right edge
        cv2.ellipse(img, (1320, 360), (140, 480), 0, 90, 270, (226, 226, 226), -1)
        # Dark brown banner (isoluminant with 70-grey desktop)
        cv2.rectangle(img, (0, 0), (1280, 90), (120, 60, 20), -1)
        cv2.putText(img, f"Slide {n}: {code}", (40, 62), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 3)
        cv2.putText(img, f"Protocol layer {n * 10 + 1} specification", (80, 240),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.1, (30, 30, 30), 2)
        cv2.putText(img, f"End of slide {n}", (980, 680), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 160), 2)
        return img

    raw_avi = tmp_path / "win_iso.avi"
    writer = cv2.VideoWriter(str(raw_avi), cv2.VideoWriter_fourcc(*"MJPG"), 5, (1280, 720))
    for n, code in ((1, "IEEE 802.2"), (2, "IEEE 802.3")):
        sl = cv2.resize(make_slide(n, code), (800, 450), interpolation=cv2.INTER_AREA)
        for k in range(30):  # 6.0 s per slide at 5 fps
            t = (n - 1) * 6.0 + k / 5.0
            fr = np.full((720, 1280, 3), 70, np.uint8)
            cv2.rectangle(fr, (0, 0), (1280, 100), (200, 200, 205), -1)
            for y in range(120, 700, 95):
                cv2.rectangle(fr, (15, y), (205, y + 80), (235, 235, 235), -1)
            fr[130:580, 240:1040] = sl
            cam = np.full((180, 180, 3), 90, np.uint8)
            cv2.circle(cam, (90 + int(25 * np.sin(t * 1.4)), 95 + int(10 * np.cos(t * 0.9))), 45, (140, 170, 210), -1)
            cam = cv2.add(cam, rng.integers(0, 25, cam.shape, dtype=np.uint8))
            fr[130:310, 1070:1250] = cam
            writer.write(fr)
    writer.release()
    mp4 = tmp_path / "win_iso.mp4"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(raw_avi), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(mp4)],
        check=True,
    )

    shown = list(
        SectionsEngine().capture(
            mp4, duration_s=12.0, work=tmp_path / "w_iso", ocr=Engines().ocr, progress=lambda *a: None, log=lambda *a: None
        ).shown
    )
    assert len(shown) == 2
    for idx, (sp, expected_sub) in enumerate(zip(shown, ("2", "3")), start=1):
        h, w = sp.picture.shape[:2]
        assert abs(w / 800 - 1.0) <= 0.05 and abs(h / 450 - 1.0) <= 0.05
        toks = set(words_of(sp.text or ""))
        assert {"slide", "ieee", "802", expected_sub, "end"} <= toks, f"slide {idx} tokens: {toks}"


def test_continuous_pan_emits_half_screen_keyframes_and_zero_speaker_labels(tmp_path):
    canvas = np.full((360, 2240, 3), 245, np.uint8)
    cv2.rectangle(canvas, (0, 0), (2240, 56), (40, 75, 140), -1)
    for idx, yr in enumerate(("1990", "2000", "2010", "2020")):
        x0 = 120 + idx * 500
        cv2.putText(canvas, f"Year {yr}", (x0, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
        cv2.rectangle(canvas, (x0, 100), (x0 + 340, 300), (210, 225, 240), -1)
        cv2.putText(canvas, f"Model {yr} Release", (x0 + 20, 210), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 2)

    raw_avi = tmp_path / "pan.avi"
    fps, dur_s = 10, 12
    n_frames = fps * dur_s
    max_x = canvas.shape[1] - 640
    writer = cv2.VideoWriter(str(raw_avi), cv2.VideoWriter_fourcc(*"MJPG"), fps, (640, 360))
    for k in range(n_frames):
        x = int(round(max_x * k / max(1, n_frames - 1)))
        writer.write(canvas[:, x : x + 640])
    writer.release()
    mp4 = tmp_path / "pan.mp4"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(raw_avi), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(mp4)],
        check=True,
    )

    shown = list(
        SectionsEngine().capture(
            mp4, duration_s=float(dur_s), work=tmp_path / "w_pan", ocr=Engines().ocr,
            progress=lambda *a: None, log=lambda *a: None,
        ).shown
    )
    assert len(shown) >= 2
    assert all(s.kind == "slide" for s in shown)
    assert all(s.picture.shape[:2] == (360, 640) for s in shown)
    union_words = set().union(*(words_of(s.text or "") for s in shown))
    assert "1990" in union_words and "2020" in union_words


def test_pointer_only_cursor_gaps_merge_into_single_slide(tmp_path):
    base = np.full((720, 1280, 3), 255, np.uint8)
    cv2.putText(base, "The Layer Cake", (420, 110), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (15, 15, 15), 3)
    for row_i, label in enumerate(("Application", "Transport", "Network", "Data Link")):
        y0 = 180 + row_i * 110
        cv2.rectangle(base, (260, y0), (1020, y0 + 85), (230, 235, 240), -1)
        cv2.rectangle(base, (260, y0), (1020, y0 + 85), (60, 60, 60), 2)
        cv2.putText(base, label, (310, y0 + 55), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (20, 20, 20), 2)

    hold1 = base.copy()
    cv2.circle(hold1, (380, 220), 7, (0, 0, 220), -1)
    hold2 = base.copy()
    cv2.circle(hold2, (820, 560), 7, (0, 0, 220), -1)

    seq: list[tuple[np.ndarray, float]] = [(hold1, 4.5)]
    for step in range(5):
        mid = base.copy()
        px = 380 + (step + 1) * 80
        py = 220 + (step + 1) * 60
        cv2.circle(mid, (px, py), 7, (0, 0, 220), -1)
        seq.append((mid, 0.5))
    seq.append((hold2, 4.5))
    mp4 = _concat_segments(tmp_path, "ptr_repeat", seq)

    shown = list(
        SectionsEngine().capture(
            mp4, duration_s=11.5, work=tmp_path / "w_ptr", ocr=Engines().ocr,
            progress=lambda *a: None, log=lambda *a: None,
        ).shown
    )
    assert len(shown) == 1
    assert shown[0].start_s <= 0.5 and shown[0].end_s >= 11.0
    assert {"layer", "cake"} <= set(words_of(shown[0].text or ""))


def test_sections_options_validation_and_toml_wiring():
    default_eng = create_sections({})
    assert (
        default_eng.timeline_fps,
        default_eng.timeline_width,
        default_eng.min_stretch_s,
        default_eng.min_subhold_s,
        default_eng.occlusion_bridge_s,
        default_eng.merge_builds,
    ) == (2.0, 640, 3.0, 2.0, 6.0, True)

    custom_opts = {
        "timeline_fps": 4.0,
        "timeline_width": 960,
        "min_stretch_s": 2.5,
        "min_subhold_s": 1.5,
        "occlusion_bridge_s": 4.0,
        "merge_builds": False,
    }
    custom_eng = Engines(Settings({**DEFAULT_ENGINES, "video": "sections"}, {"video": {"sections": custom_opts}})).video
    assert isinstance(custom_eng, SectionsEngine)
    assert (
        custom_eng.timeline_fps,
        custom_eng.timeline_width,
        custom_eng.min_stretch_s,
        custom_eng.min_subhold_s,
        custom_eng.occlusion_bridge_s,
        custom_eng.merge_builds,
    ) == (4.0, 960, 2.5, 1.5, 4.0, False)

    bad_cases = [
        {"unknown_knob": 1},
        {"timeline_fps": 0.2},
        {"timeline_fps": 12.0},
        {"timeline_fps": True},
        {"timeline_width": 200},
        {"timeline_width": 1600},
        {"timeline_width": 640.5},
        {"timeline_width": False},
        {"min_stretch_s": 0.0},
        {"min_subhold_s": -1.0},
        {"occlusion_bridge_s": -0.5},
        {"merge_builds": 1},
        {"merge_builds": "false"},
    ]
    for bad in bad_cases:
        with pytest.raises(ValueError):
            create_sections(bad)


def test_configurable_merge_builds_occlusion_bridge_and_high_detail_preset(tmp_path):
    f1 = np.full((720, 1280, 3), 255, dtype=np.uint8)
    cv2.putText(f1, "Architecture Overview", (80, 160), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (0, 0, 0), 3)
    f2 = f1.copy()
    cv2.putText(f2, "1. Distributed consensus layer", (80, 300), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2)
    f_blank = np.zeros((720, 1280, 3), dtype=np.uint8)
    vid = _concat_segments(tmp_path, "cfg_build_occ", [(f1, 4), (f2, 4), (f_blank, 2), (f2, 5)])
    ocr = Engines().ocr

    # 1. merge_builds=False keeps progressive build steps distinct, while occlusion_bridge_s=6.0 stitches f2 across blank
    unmerged = list(
        SectionsEngine(merge_builds=False, occlusion_bridge_s=6.0).capture(
            vid, duration_s=15.0, work=tmp_path / "w_unmerged", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
        ).shown
    )
    assert len(unmerged) == 2
    assert "consensus" not in words_of(unmerged[0].text or "")
    assert "consensus" in words_of(unmerged[1].text or "")
    assert unmerged[1].start_s <= 4.5 and unmerged[1].end_s >= 14.5

    # 2. occlusion_bridge_s=0.0 disables stitching across the 2s blank interruption
    unbridged = list(
        SectionsEngine(merge_builds=False, occlusion_bridge_s=0.0).capture(
            vid, duration_s=15.0, work=tmp_path / "w_unbridged", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
        ).shown
    )
    assert len(unbridged) == 3

    # 3. High-detail scan preset (4.0 fps, 960px) scales windows and dimensions cleanly
    frames_960, tw, th = decode_timeline_640(vid, 1280, 720, 15.0, fps=4.0, max_dim=960)
    assert (tw, th) == (960, 544) and frames_960.shape[1:] == (544, 960)  # both dimensions divisible by 8
    high_detail = list(
        SectionsEngine(timeline_fps=4.0, timeline_width=960, merge_builds=True, occlusion_bridge_s=6.0).capture(
            vid, duration_s=15.0, work=tmp_path / "w_hi", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
        ).shown
    )
    assert len(high_detail) == 1
    assert "consensus" in words_of(high_detail[0].text or "")


def test_spotlight_cards_blinking_cursor_and_zoom_out_superset_edge_cases(tmp_path):
    from ffdrive.engines.video.sections.builds import consolidate_spans
    from ffdrive.engines.video.sections.stretches import FrameStash, make_candidate

    ocr = Engines().ocr

    # 1. 4-card visual deixis spotlight sequence: keeps 4 highlighted cards distinct while folding intra-card pill blinks
    titles = ("TRACING", "TESTING", "EXPERIMENTS", "MONITORING")
    colors = ((220, 200, 35), (210, 55, 175), (30, 145, 235), (120, 215, 45))

    def card_frame(active_idx: int, pill_row: int = 0) -> np.ndarray:
        canvas = np.full((360, 640, 3), (18, 12, 10), dtype=np.uint8)
        cv2.putText(canvas, "OBSERVABILITY LAYER", (185, 44), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (215, 215, 220), 2)
        for idx, (title, bgr) in enumerate(zip(titles, colors)):
            x0 = 20 + idx * 154
            x1 = x0 + 142
            if idx == active_idx:
                cv2.rectangle(canvas, (x0, 80), (x1, 320), tuple(int(c * 0.25) for c in bgr), -1)
                cv2.rectangle(canvas, (x0, 80), (x1, 320), bgr, 3)
                py = 172 + pill_row * 44
                cv2.rectangle(canvas, (x0 + 8, py), (x1 - 8, py + 30), tuple(int(c * 0.45) for c in bgr), -1)
                txt_col = (240, 240, 245)
            else:
                cv2.rectangle(canvas, (x0, 80), (x1, 320), (42, 38, 48), 1)
                txt_col = (118, 114, 126)
            cv2.putText(canvas, title, (x0 + 10, 132), cv2.FONT_HERSHEY_SIMPLEX, 0.48, txt_col, 1)
            cv2.putText(canvas, "Step trace", (x0 + 12, 193), cv2.FONT_HERSHEY_SIMPLEX, 0.44, txt_col, 1)
            cv2.putText(canvas, "Token rate", (x0 + 12, 237), cv2.FONT_HERSHEY_SIMPLEX, 0.44, txt_col, 1)
        return canvas

    spotlight_seq = [
        (card_frame(0, 0), 3.5),
        (card_frame(0, 1), 3.5),
        (card_frame(1, 0), 4.0),
        (card_frame(2, 0), 3.5),
        (card_frame(2, 1), 3.5),
        (card_frame(3, 0), 4.0),
    ]
    spot_vid = _concat_segments(tmp_path, "spotlight_4cards", spotlight_seq)
    shown_spot = list(
        SectionsEngine(merge_builds=True).capture(
            spot_vid, duration_s=22.0, work=tmp_path / "w_spot", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
        ).shown
    )
    assert len(shown_spot) == 4
    assert [round(s.start_s) for s in shown_spot] == [0, 7, 11, 18]

    # 2. 1 Hz blinking cursor on a completed progressive bullet build does not drop the final bullet plateau
    b1 = np.full((720, 1280, 3), (20, 15, 12), dtype=np.uint8)
    cv2.putText(b1, "PROMPT TEMPLATES", (80, 150), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (235, 235, 240), 3)
    cv2.putText(b1, "1. Structured prompt inputs", (80, 290), cv2.FONT_HERSHEY_SIMPLEX, 1.15, (210, 215, 225), 2)
    b2_off = b1.copy()
    cv2.putText(b2_off, "2. Maintainable pipeline code", (80, 395), cv2.FONT_HERSHEY_SIMPLEX, 1.15, (140, 235, 195), 2)
    b2_on = b2_off.copy()
    cv2.rectangle(b2_on, (672, 362), (690, 402), (140, 235, 195), -1)

    blink_seq: list[tuple[np.ndarray, float]] = [(b1, 4.0)]
    for step_i in range(10):
        blink_seq.append((b2_on if step_i % 2 == 0 else b2_off, 0.5))
    blink_vid = _concat_segments(tmp_path, "blink_cursor", blink_seq)
    shown_blink = list(
        SectionsEngine(merge_builds=True).capture(
            blink_vid, duration_s=9.0, work=tmp_path / "w_blink", ocr=ocr, progress=lambda *a: None, log=lambda *a: None
        ).shown
    )
    assert len(shown_blink) == 1
    assert "maintainable" in words_of(shown_blink[0].text or "")

    # 3. Short mid-zoom sub-crop folds forward into its immediately following zoomed-out superset when merge_builds=True
    full = np.full((540, 960, 3), (18, 14, 12), dtype=np.uint8)
    cv2.putText(full, "THE HONEST TAKE", (48, 72), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (235, 235, 240), 3)
    card_specs = (
        ("HEAVY ABSTRACTIONS", "Debugging framework layers", "Overhead on simple calls"),
        ("API CHURN", "Shifted under production teams", "Weeks of early refactoring"),
        ("BLACK BOX PIPELINES", "Observability afterthought", "Cannot improve blind runs"),
    )
    for idx, (heading, line1, line2) in enumerate(card_specs):
        x0 = 48 + idx * 296
        cv2.rectangle(full, (x0, 110), (x0 + 272, 285), (85, 80, 105), 2)
        cv2.putText(full, heading, (x0 + 14, 156), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (220, 180, 90), 2)
        cv2.putText(full, line1, (x0 + 14, 212), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (190, 190, 200), 1)
        cv2.putText(full, line2, (x0 + 14, 252), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (190, 190, 200), 1)
    cv2.rectangle(full, (48, 325), (912, 495), (55, 120, 95), 2)
    cv2.putText(full, "SIMPLE TASK? SKIP IT. COMPLEX AGENT? THIS IS YOUR STACK.",
                (76, 420), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (140, 235, 195), 2)
    subcrop = cv2.resize(full[18:342, 360:936], (960, 540), interpolation=cv2.INTER_LINEAR)

    stash = FrameStash(tmp_path / "w_zoom")
    try:
        c_sub = make_candidate(stash, "slide", 0.0, 4.5, (0, 0, 960, 540), subcrop, ocr.read(subcrop))
        c_full = make_candidate(stash, "slide", 4.5, 16.0, (0, 0, 960, 540), full, ocr.read(full))
        assert len(consolidate_spans([c_sub, c_full], merge_builds=False)) == 2
        folded = consolidate_spans([c_sub, c_full], merge_builds=True)
        assert len(folded) == 1 and folded[0].start_s == 0.0 and folded[0].end_s == 16.0
        assert "complex" in words_of(folded[0].text)
    finally:
        stash.cleanup()

