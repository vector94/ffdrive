"""Tests for `ffdrive.engines.video.agentic`: budget configuration, offline determinism, spoken gap rescue,
diagram reading, B-roll filtering, spotlight preservation, and live Ollama VLM integration."""

from __future__ import annotations

from pathlib import Path
import subprocess
from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
import pytest

from fake_vlm import NOTHING_LISTENS, fake_ollama, start_fake_ollama  # noqa: F401
from ffdrive.core.models import Sentence
from ffdrive.core.probe import probe_media
from ffdrive.engines import Engines
from ffdrive.engines.video.agentic import DEFAULT_MAX_VLM_CALLS, DEFAULT_VLM_MODEL, LOCAL_OLLAMA, create
from ffdrive.engines.video.agentic.vlm import vlm_ready

DECK_WORDS = ("kickoff", "launch", "budget", "questions")


def _run(engine, video: Path, work: Path, speech: list[Sentence] | tuple[Sentence, ...] = ()) -> SimpleNamespace:
    info = probe_media(video)
    progress: list[float] = []
    events: list[tuple[str, str, dict[str, Any]]] = []
    capture = engine.capture(
        video,
        duration_s=info.duration_s,
        work=work,
        ocr=Engines().ocr,
        progress=lambda fraction, text: progress.append(fraction),
        log=lambda event, message, data: events.append((event, message, data)),
        speech=speech,
    )
    return SimpleNamespace(
        capture=capture,
        shown=list(capture.shown),
        progress=progress,
        events=events,
        duration_s=info.duration_s,
    )


def _encode_synthetic_video(out_path: Path, segments: list[tuple[np.ndarray, float]], *, fps: int = 8) -> Path:
    """Write a synthetic H.264 MP4 from `(bgr_frame, duration_s)` segments."""
    h, w = segments[0][0].shape[:2]
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-s",
        f"{w}x{h}",
        "-r",
        str(fps),
        "-i",
        "-",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(out_path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for frame_bgr, dur_s in segments:
            n_frames = max(1, round(dur_s * fps))
            raw = frame_bgr.tobytes()
            for _ in range(n_frames):
                proc.stdin.write(raw)
    finally:
        proc.stdin.close()
        rc = proc.wait()
    assert rc == 0
    return out_path


def test_options_and_budget_validation(monkeypatch):
    monkeypatch.delenv("FFDRIVE_OLLAMA_URL", raising=False)
    default_eng = create({})
    assert default_eng.config.vlm_model == DEFAULT_VLM_MODEL
    assert default_eng.config.ollama_url == LOCAL_OLLAMA
    assert default_eng.config.max_vlm_calls == DEFAULT_MAX_VLM_CALLS
    assert default_eng.config.use_vlm is True

    monkeypatch.setenv("FFDRIVE_OLLAMA_URL", "http://gpu-host:11434/")
    env_eng = create({"max_vlm_calls": 4, "read_diagrams": False, "rescue_spoken_gaps": False, "min_stretch_s": 2.5})
    assert env_eng.config.ollama_url == "http://gpu-host:11434"
    assert env_eng.config.max_vlm_calls == 4
    assert env_eng.config.read_diagrams is False
    assert env_eng.config.rescue_spoken_gaps is False
    assert env_eng.config.min_stretch_s == 2.5

    with pytest.raises(ValueError, match="max_vlm_calls"):
        create({"max_vlm_calls": -1})
    with pytest.raises(ValueError, match="min_stretch_s"):
        create({"min_stretch_s": 0})
    with pytest.raises(ValueError, match="true or false"):
        create({"use_vlm": "yes"})
    with pytest.raises(ValueError, match="vlm_model"):
        create({"vlm_model": "   "})


def test_offline_fallback_captures_talk_meeting_and_vfr_cleanly(samples, tmp_path):
    engine = create({"url": NOTHING_LISTENS})
    res = _run(engine, samples.video, tmp_path / "talk")
    assert res.shown and all(item.kind == "slide" for item in res.shown)
    assert res.progress[0] == 0.0 and res.progress[-1] == 1.0 and res.progress == sorted(res.progress)
    assert all(a.end_s <= b.start_s + 0.01 for a, b in zip(res.shown, res.shown[1:]))
    words = " ".join(item.text or "" for item in res.shown).lower()
    assert all(w in words for w in DECK_WORDS)
    assert any(ev == "blank" for ev, _, _ in res.events)
    assert any(ev == "agent" and "not in Ollama" in msg for ev, msg, _ in res.events)

    # Moving webcam in meeting layout and VFR changes-only stream both succeed deterministically
    meet = _run(engine, samples.meeting, tmp_path / "meet")
    assert sum(w in " ".join(it.text or "" for it in meet.shown).lower() for w in DECK_WORDS) >= 3

    vfr = _run(engine, samples.changes_only, tmp_path / "vfr")
    assert sum(w in " ".join(it.text or "" for it in vfr.shown).lower() for w in DECK_WORDS) >= 3


def test_spoken_deictic_cue_rescues_brief_clicked_past_slide(samples, tmp_path, fake_ollama):
    url, asked = fake_ollama

    # 1. Without a spoken visual cue, the 1.5s slide ('Launch plan' at 20.0-21.5s) is skipped as an accidental click-past
    silent = _run(create({"url": url, "max_vlm_calls": 6}), samples.clicked_past, tmp_path / "silent", speech=())
    silent_words = " ".join(it.text or "" for it in silent.shown).lower()
    assert "kickoff" in silent_words and "budget" in silent_words
    assert "launch" not in silent_words

    # 2. When the speaker explicitly points to that 1.5s slide verbally, gap rescue zooms in and keeps it
    spoken = [Sentence(20.1, 21.4, "Take a look at this slide on screen — the launch moves to the second quarter.")]
    rescued = _run(create({"url": url, "max_vlm_calls": 6}), samples.clicked_past, tmp_path / "rescued", speech=spoken)
    rescued_words = " ".join(it.text or "" for it in rescued.shown).lower()
    assert "launch" in rescued_words
    assert any(ev == "agent_rescue" for ev, _, _ in rescued.events)
    assert len(asked) >= 1


def test_diagram_reading_broll_filtering_and_strict_vlm_budget(tmp_path):
    # Frame 1: Pure graphical flowchart boxes/arrows (no OCR text) -> VLM reads diagram text
    f_diag = np.full((360, 640, 3), 24, dtype=np.uint8)
    for x0 in (50, 250, 450):
        cv2.rectangle(f_diag, (x0, 120), (x0 + 130, 230), (230, 190, 50), 3)
    cv2.arrowedLine(f_diag, (182, 175), (246, 175), (230, 230, 230), 3)
    cv2.arrowedLine(f_diag, (382, 175), (446, 175), (230, 230, 230), 3)

    # Frame 2: Decorative geometric B-roll pattern -> VLM drops as B-roll
    f_broll = np.full((360, 640, 3), 30, dtype=np.uint8)
    for r in range(30, 160, 25):
        cv2.circle(f_broll, (320, 180), r, (90, 180, 240), 2)

    # Frame 3: Extra graphical frame to test max_vlm_calls budget cap
    f_extra = np.full((360, 640, 3), 26, dtype=np.uint8)
    cv2.rectangle(f_extra, (100, 80), (540, 280), (80, 220, 120), 3)
    cv2.line(f_extra, (100, 180), (540, 180), (80, 220, 120), 2)

    vid = _encode_synthetic_video(
        tmp_path / "diagrams.mp4",
        [(f_diag, 4.0), (f_broll, 4.0), (f_extra, 4.0)],
    )

    def scripted_vlm(body: dict[str, Any], call_num: int) -> dict[str, Any]:
        if call_num == 1:
            return {
                "kind": "slide",
                "keep": True,
                "visible_text": "Ingest -> Embed -> Index",
                "reason": "Three-stage pipeline flowchart",
            }
        return {
            "kind": "broll",
            "keep": False,
            "visible_text": "",
            "reason": "Decorative concentric transition rings",
        }

    server, url, asked = start_fake_ollama(responder=scripted_vlm)
    try:
        # Budget capped at 2 calls despite 3 graphical stretches
        engine = create({"url": url, "max_vlm_calls": 2})
        res = _run(
            engine,
            vid,
            tmp_path / "work",
            speech=[Sentence(0.5, 3.5, "Here is our three-stage ingest, embed, and index pipeline.")],
        )
    finally:
        server.shutdown()

    assert len(asked) == 2  # strictly respects max_vlm_calls=2
    assert len(res.shown) == 2  # B-roll dropped, flowchart + unbudgeted 3rd frame kept safely
    assert any("Ingest -> Embed -> Index" in (it.text or "") for it in res.shown)
    assert any(ev == "agent_read" for ev, _, _ in res.events)
    assert any(ev == "agent_drop_broll" for ev, _, _ in res.events)


def test_spotlighted_dark_cards_stay_distinct_without_burning_build_merges(tmp_path):
    cards = []
    colors = [(255, 220, 40), (220, 70, 230), (40, 150, 255), (80, 230, 110)]
    positions = [(40, 60), (330, 60), (40, 200), (330, 200)]
    for active_idx in range(4):
        canvas = np.full((360, 640, 3), 20, dtype=np.uint8)
        cv2.putText(canvas, "LANGSMITH PILLARS", (190, 36), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (235, 235, 235), 2)
        for idx, (x0, y0) in enumerate(positions):
            col = colors[idx] if idx == active_idx else (65, 65, 65)
            thick = 4 if idx == active_idx else 1
            cv2.rectangle(canvas, (x0, y0), (x0 + 260, y0 + 115), col, thick)
            cv2.putText(canvas, f"CARD {idx + 1} METRICS", (x0 + 22, y0 + 65), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (230, 230, 230), 2)
        cards.append((canvas, 3.8))

    vid = _encode_synthetic_video(tmp_path / "spotlights.mp4", cards)
    res = _run(create({"max_vlm_calls": 0}), vid, tmp_path / "work")
    assert len(res.shown) == 4


def test_blinking_cursor_slide_confirms_as_single_clean_slide(tmp_path):
    p1 = np.full((360, 640, 3), 255, dtype=np.uint8)
    cv2.putText(p1, "INTRO ARCHITECTURE", (60, 90), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (20, 20, 20), 2)
    cv2.putText(p1, "Overview of modules", (60, 150), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (20, 20, 20), 2)

    p2_off = np.full((360, 640, 3), 255, dtype=np.uint8)
    cv2.putText(p2_off, "PROMPT TEMPLATES", (60, 90), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (20, 20, 20), 2)
    cv2.putText(p2_off, "Write reusable system prompts", (60, 150), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (20, 20, 20), 2)
    p2_on = p2_off.copy()
    cv2.rectangle(p2_on, (430, 128), (436, 158), (20, 20, 20), -1)  # blinking cursor bar

    segments: list[tuple[np.ndarray, float]] = [(p1, 4.0)]
    for i in range(10):  # 5.0s of 1 Hz cursor blinking (0.5s ON, 0.5s OFF)
        segments.append((p2_on if i % 2 == 0 else p2_off, 0.5))

    vid = _encode_synthetic_video(tmp_path / "cursor_blink.mp4", segments)
    res = _run(create({"max_vlm_calls": 0}), vid, tmp_path / "work")
    assert len(res.shown) == 2
    assert "INTRO" in (res.shown[0].text or "").upper()
    assert "PROMPT" in (res.shown[1].text or "").upper()


@pytest.mark.slow
def test_live_local_gemma4_reads_diagram_when_ollama_is_running(tmp_path):
    if not vlm_ready(LOCAL_OLLAMA, DEFAULT_VLM_MODEL):
        pytest.skip(f"Ollama with {DEFAULT_VLM_MODEL} is not running locally")

    diag = np.full((360, 640, 3), 22, dtype=np.uint8)
    cv2.rectangle(diag, (40, 120), (240, 230), (240, 190, 40), 3)
    cv2.putText(diag, "PROMPT", (80, 185), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (245, 245, 245), 2)
    cv2.arrowedLine(diag, (250, 175), (380, 175), (245, 245, 245), 3)
    cv2.rectangle(diag, (390, 120), (590, 230), (80, 210, 120), 3)
    cv2.putText(diag, "AGENT", (435, 185), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (245, 245, 245), 2)

    vid = _encode_synthetic_video(tmp_path / "live_diag.mp4", [(diag, 4.0)])
    # Use a blank-returning OCR stub so VLM diagram reading is guaranteed to be exercised
    class BlindOcr:
        def read(self, image_bgr: np.ndarray) -> str:
            return ""

        def read_closely(self, image_bgr: np.ndarray) -> tuple[str, bool]:
            return "", False

    info = probe_media(vid)
    events: list[tuple[str, str, dict[str, Any]]] = []
    engine = create({"url": LOCAL_OLLAMA, "vlm_model": DEFAULT_VLM_MODEL, "max_vlm_calls": 2})
    cap = engine.capture(
        vid,
        duration_s=info.duration_s,
        work=tmp_path / "work",
        ocr=BlindOcr(),
        progress=lambda *a: None,
        log=lambda e, m, d: events.append((e, m, d)),
        speech=[Sentence(0.5, 3.5, "A user prompt flows directly into the agent.")],
    )
    shown = list(cap.shown)
    assert len(shown) == 1
    text_lower = (shown[0].text or "").lower()
    assert "prompt" in text_lower or "agent" in text_lower
    assert any(ev == "agent_read" for ev, _, _ in events)
