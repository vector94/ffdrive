"""Tests for scaled dot-product self-attention and speech-to-screen cross-attention in `sections`."""

from __future__ import annotations

from pathlib import Path
import subprocess

import cv2
import numpy as np
import pytest

from ffdrive.core.models import Sentence
from ffdrive.core.probe import probe_media
from ffdrive.core.words import words_of
from ffdrive.engines import Engines
from ffdrive.engines.video.sections import create as create_sections
from ffdrive.engines.video.sections.attention import (
    CorpusIdfModel,
    compute_speech_screen_cross_attention,
    embed_texts_idf,
    scaled_dot_product_attention,
    should_rescue_hold_by_cross_attention,
)
from ffdrive.engines.video.sections.builds import consolidate_spans
from ffdrive.engines.video.sections.engine import SectionsEngine
from ffdrive.engines.video.sections.session import decode_timeline_640
from ffdrive.engines.video.sections.stretches import FrameStash, make_candidate
from ffdrive.engines.video.sections.timeline import compute_timeline_tensors, decode_regimes_viterbi


def _encode_raw_frames(out_path: Path, frames_bgr: list[np.ndarray], *, fps: int = 10) -> Path:
    h, w = frames_bgr[0].shape[:2]
    proc = subprocess.Popen(
        [
            "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out_path),
        ],
        stdin=subprocess.PIPE,
    )
    assert proc.stdin is not None
    try:
        for fr in frames_bgr:
            proc.stdin.write(fr.tobytes())
    finally:
        proc.stdin.close()
        rc = proc.wait()
    assert rc == 0
    return out_path


def test_scaled_dot_product_attention_and_ocr_typo_resilient_embeddings():
    q = np.array([[2.0, 0.0], [0.0, 2.0]], dtype=np.float32)
    k = np.array([[2.0, 0.0], [0.0, 2.0], [1.0, 1.0]], dtype=np.float32)
    v = np.array([[10.0, 0.0], [0.0, 20.0], [5.0, 5.0]], dtype=np.float32)
    bias = np.array([[0.0, 0.0, -np.inf], [-np.inf, 0.0, 0.0]], dtype=np.float32)

    weights, out = scaled_dot_product_attention(q, k, v, bias=bias)
    assert out is not None
    assert np.allclose(weights.sum(axis=-1), 1.0, atol=1e-5)
    assert weights[0, 2] == 0.0 and weights[1, 0] == 0.0
    assert weights[0, 0] > 0.90 and weights[1, 1] > 0.75
    assert out[0, 0] > 9.0 and out[1, 1] > 15.0

    # Character 4-gram + stem IDF projection aligns noisy OCR with clean spoken text
    emb = embed_texts_idf([
        "We run evaluation and A/B testing across prompt variants.",
        "EVALUATLON & AJB TESTLNG | Prompt varlants",
        "Quarterly budget allocation and hiring headcount",
    ])
    sim_match = float(np.dot(emb[0], emb[1]))
    sim_unrelated = float(np.dot(emb[0], emb[2]))
    assert sim_match > 0.35 and sim_match > sim_unrelated + 0.25


def test_windowed_timeline_self_attention_peaks_on_slow_cross_dissolve(tmp_path):
    s1 = np.full((360, 640, 3), 245, dtype=np.uint8)
    cv2.putText(s1, " ARCHITECTURE PHASE 1", (45, 110), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 2)
    cv2.rectangle(s1, (55, 160), (280, 290), (40, 90, 200), 3)

    s2 = np.full((360, 640, 3), 245, dtype=np.uint8)
    cv2.putText(s2, "PRODUCTION DEPLOYMENT", (45, 250), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 2)
    cv2.circle(s2, (480, 130), 65, (30, 160, 70), 3)

    fps = 10
    frames: list[np.ndarray] = []
    frames.extend([s1] * (5 * fps))  # 0.0 - 5.0s: Plateau 1
    for i in range(1, 26):  # 5.0 - 7.5s: 2.5s slow linear cross-dissolve
        alpha = i / 26.0
        blended = cv2.addWeighted(s1, 1.0 - alpha, s2, alpha, 0.0)
        frames.append(blended)
    frames.extend([s2] * (5 * fps))  # 7.5 - 12.5s: Plateau 2

    vid = _encode_raw_frames(tmp_path / "slow_dissolve.mp4", frames, fps=fps)
    tl_frames, _, _ = decode_timeline_640(vid, 640, 360, 12.5, fps=2.0, max_dim=640)
    tt = compute_timeline_tensors(tl_frames, fps=2.0, use_attention=True)

    # Self-attention novelty peaks inside the 5.0..7.5s dissolve window (indices 10..15) and stays low on plateaus
    mid_peak = float(tt.attn_novelty[9:17].max())
    plateau_noise = max(float(tt.attn_novelty[3:8].max()), float(tt.attn_novelty[18:22].max()))
    assert mid_peak >= 0.40 and mid_peak > plateau_noise + 0.30

    # Viterbi keeps the cross-dissolving slide deck in the static regime instead of chattering into dynamic
    regimes = decode_regimes_viterbi(tt)
    assert all(r == "static" for _, _, r in regimes)

    shown = list(
        SectionsEngine(use_attention=True).capture(
            vid, duration_s=12.5, work=tmp_path / "work", ocr=Engines().ocr,
            progress=lambda *a: None, log=lambda *a: None,
        ).shown
    )
    assert len(shown) == 2
    assert "architecture" in words_of(shown[0].text or "")
    assert "deployment" in words_of(shown[1].text or "")


def test_speech_screen_cross_attention_rescues_brief_slide_only_when_spoken_about(samples, tmp_path):
    info = probe_media(samples.clicked_past)
    ocr = Engines().ocr

    # 1. Silent / unrelated speech: the 1.5s clicked-past slide ('Launch plan' at 20.0-21.5s) is NOT rescued
    unrelated = [Sentence(19.5, 22.0, "Welcome everyone, grab a coffee while we settle in.")]
    silent_shown = list(
        SectionsEngine(use_attention=True).capture(
            samples.clicked_past, duration_s=info.duration_s, work=tmp_path / "unrel", ocr=ocr,
            progress=lambda *a: None, log=lambda *a: None, speech=unrelated,
        ).shown
    )
    assert "launch" not in " ".join(it.text or "" for it in silent_shown).lower()

    # 2. Spoken query grounds the 1.5s 'Launch plan' slide: cross-attention rescues it cleanly!
    grounded = [Sentence(20.1, 21.4, "Look at this slide: the launch plan moves into the second quarter.")]
    events: list[str] = []
    rescued_shown = list(
        SectionsEngine(use_attention=True).capture(
            samples.clicked_past, duration_s=info.duration_s, work=tmp_path / "rescued", ocr=ocr,
            progress=lambda *a: None, log=lambda e, m, d: events.append(e), speech=grounded,
        ).shown
    )
    assert "launch" in " ".join(it.text or "" for it in rescued_shown).lower()
    assert "attention" in events
    assert all(a.end_s <= b.start_s + 0.01 for a, b in zip(rescued_shown, rescued_shown[1:]))

    # 3. Disabling `use_attention=False` turns off cross-attention rescue cleanly
    off_eng = create_sections({"use_attention": False})
    assert off_eng.use_attention is False
    off_shown = list(
        off_eng.capture(
            samples.clicked_past, duration_s=info.duration_s, work=tmp_path / "off", ocr=ocr,
            progress=lambda *a: None, log=lambda *a: None, speech=grounded,
        ).shown
    )
    assert "launch" not in " ".join(it.text or "" for it in off_shown).lower()

    with pytest.raises(ValueError, match="use_attention"):
        create_sections({"use_attention": "yes"})


def test_multihead_nonlocal_self_attention_propagates_completed_build_across_long_speaker_cut(tmp_path):
    s_part = np.full((720, 1280, 3), 255, dtype=np.uint8)
    cv2.putText(s_part, "DISTRIBUTED CACHE", (80, 150), cv2.FONT_HERSHEY_SIMPLEX, 1.7, (15, 15, 15), 3)
    cv2.putText(s_part, "1. Read-through lookup path", (80, 290), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (15, 15, 15), 2)

    s_full = s_part.copy()
    cv2.putText(s_full, "2. Write-behind invalidation queue", (80, 400), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (15, 15, 15), 2)

    spk = np.full((720, 1280, 3), 60, dtype=np.uint8)
    ocr = Engines().ocr
    txt_part = ocr.read(s_part)
    txt_full = ocr.read(s_full)

    # Without attention: the 26s speaker interlude (> occlusion_bridge_s=6.0s) leaves span 0 with the incomplete slide
    stash_off = FrameStash(tmp_path / "s_off")
    try:
        spans_off = [
            make_candidate(stash_off, "slide", 0.0, 12.0, (0, 0, 1280, 720), s_part, txt_part),
            make_candidate(stash_off, "camera_people", 12.0, 38.0, (0, 0, 1280, 720), spk, ""),
            make_candidate(stash_off, "slide", 38.0, 55.0, (0, 0, 1280, 720), s_full, txt_full),
        ]
        out_off = consolidate_spans(spans_off, merge_builds=True, use_attention=False)
        assert len(out_off) == 3
        assert "invalidation" not in words_of(out_off[0].text)
    finally:
        stash_off.cleanup()

    # With multi-head non-local self-attention: span 0 upgrades its Value to the completed slide while keeping speaker!
    stash_on = FrameStash(tmp_path / "s_on")
    try:
        joined_pairs: list[tuple[float, float]] = []
        spans_on = [
            make_candidate(stash_on, "slide", 0.0, 12.0, (0, 0, 1280, 720), s_part, txt_part),
            make_candidate(stash_on, "camera_people", 12.0, 38.0, (0, 0, 1280, 720), spk, ""),
            make_candidate(stash_on, "slide", 38.0, 55.0, (0, 0, 1280, 720), s_full, txt_full),
        ]
        out_on = consolidate_spans(
            spans_on,
            on_join=lambda a, b: joined_pairs.append((a.start_s, b.start_s)),
            merge_builds=True,
            use_attention=True,
        )
        assert len(out_on) == 3
        assert out_on[1].kind == "camera_people" and (out_on[1].start_s, out_on[1].end_s) == (12.0, 38.0)
        assert "invalidation" in words_of(out_on[0].text)
        assert out_on[0].frame_path == out_on[2].frame_path
        assert joined_pairs == [(0.0, 38.0)]
    finally:
        stash_on.cleanup()


def test_bidirectional_cross_attention_separates_spoken_topics():
    speech = [
        Sentence(1.0, 7.0, "First we configure Redis memory eviction policies for hot keys."),
        Sentence(9.0, 15.0, "Next we switch to Kafka partition replication for event durability."),
    ]
    prof = compute_speech_screen_cross_attention(
        speech,
        [(0.0, 8.0), (8.0, 16.0)],
        ["ARCHITECTURE | Redis eviction policies", "ARCHITECTURE | Kafka partition replication"],
    )
    assert prof.s2v_weights[0, 0] > 0.85 and prof.s2v_weights[1, 1] > 0.85
    ctx_cos = float(np.dot(prof.span_spoken_ctx[0], prof.span_spoken_ctx[1]))
    assert ctx_cos < 0.20


def test_dustbin_and_differential_attention_rejects_deck_header_and_off_slide_chatter():
    deck_slides = [
        "KUBERNETES ARCHITECTURE | Control plane API server",
        "KUBERNETES ARCHITECTURE | Etcd quorum consensus",
        "KUBERNETES ARCHITECTURE | Scheduler pod affinity",
        "KUBERNETES ARCHITECTURE | Kubelet node lifecycle",
        "KUBERNETES ARCHITECTURE | Ingress traffic splitting",
        "KUBERNETES ARCHITECTURE | Cluster autoscaler",
    ]
    off_slide_speech = [
        Sentence(10.0, 12.0, "In our Kubernetes architecture talk we will check cluster autoscaler next."),
    ]
    corpus = CorpusIdfModel.fit([s.text for s in off_slide_speech], deck_slides)
    assert "kubernetes" in corpus.ubiquitous_words
    assert "architecture" in corpus.ubiquitous_words

    # Sharing only ubiquitous deck-header words ('Kubernetes architecture') routes attention to dustbin -> False
    keep_noise, _ = should_rescue_hold_by_cross_attention(
        10.2,
        11.8,
        "KUBERNETES ARCHITECTURE | Ingress traffic splitting",
        off_slide_speech,
        [deck_slides[3], deck_slides[5]],
        corpus_model=corpus,
    )
    assert keep_noise is False

    # Grounded speech matching novel slide words ('ingress traffic splitting') overcomes dustbin + neighbor baseline -> True
    grounded_speech = [
        Sentence(10.0, 12.0, "Here ingress traffic splitting routes canary requests safely."),
    ]
    corpus_g = CorpusIdfModel.fit([s.text for s in grounded_speech], deck_slides)
    keep_good, score_good = should_rescue_hold_by_cross_attention(
        10.2,
        11.8,
        "KUBERNETES ARCHITECTURE | Ingress traffic splitting",
        grounded_speech,
        [deck_slides[3], deck_slides[5]],
        corpus_model=corpus_g,
    )
    assert keep_good is True and score_good >= 0.50


def test_hard_cut_boundary_invariant_under_foote_self_attention(tmp_path):
    slide_a = np.full((360, 640, 3), 248, dtype=np.uint8)
    cv2.putText(slide_a, "STATIC OVERVIEW SLIDE", (50, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (25, 25, 25), 2)
    cv2.rectangle(slide_a, (50, 140), (580, 300), (60, 100, 190), 2)

    fps = 10
    frames: list[np.ndarray] = [slide_a] * (10 * fps)  # 0.0 - 10.0s static slide
    # 10.0 - 25.0s: hard cut to slide with large embedded moving animation
    rng = np.random.default_rng(7)
    for k in range(15 * fps):
        fr = np.full((360, 640, 3), 240, dtype=np.uint8)
        cv2.putText(fr, "LIVE EMBEDDED SIMULATION", (40, 65), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (20, 20, 20), 2)
        patch = rng.integers(30, 225, size=(210, 440, 3), dtype=np.uint8)
        x_off = 80 + int(30 * np.sin(k * 0.35))
        fr[105:315, x_off : x_off + 440] = patch
        frames.append(fr)

    vid = _encode_raw_frames(tmp_path / "hard_cut_embed.mp4", frames, fps=fps)
    tl_frames, _, _ = decode_timeline_640(vid, 640, 360, 25.0, fps=2.0, max_dim=640)

    reg_off = decode_regimes_viterbi(compute_timeline_tensors(tl_frames, fps=2.0, use_attention=False))
    reg_on = decode_regimes_viterbi(compute_timeline_tensors(tl_frames, fps=2.0, use_attention=True))
    assert reg_on == reg_off


def test_inplace_build_upgrade_and_anti_sandwich_integrity(tmp_path):
    ocr = Engines().ocr
    fps = 10

    # 1. Brief additive build at end of slide upgrades in-place (1 slide, no fragmentation)
    base_s = np.full((360, 640, 3), 255, dtype=np.uint8)
    cv2.putText(base_s, "PIPELINE OVERVIEW", (45, 90), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (15, 15, 15), 2)
    cv2.putText(base_s, "1. Schema ingestion", (45, 175), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (15, 15, 15), 2)

    full_s = base_s.copy()
    cv2.putText(full_s, "2. Contract validation", (45, 250), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (15, 15, 15), 2)

    vid_build = _encode_raw_frames(
        tmp_path / "brief_build.mp4",
        [base_s] * (6 * fps) + [full_s] * int(1.6 * fps),
        fps=fps,
    )
    build_speech = [
        Sentence(1.0, 5.0, "First we run schema ingestion from upstream sources."),
        Sentence(6.0, 7.5, "Second contract validation enforces strict field types."),
    ]
    shown_build = list(
        SectionsEngine(use_attention=True).capture(
            vid_build, duration_s=7.6, work=tmp_path / "w_build", ocr=ocr,
            progress=lambda *a: None, log=lambda *a: None, speech=build_speech,
        ).shown
    )
    assert len(shown_build) == 1
    assert "validation" in words_of(shown_build[0].text or "")

    # 2. Anti-sandwich `A -> B -> A` guard: brief transient overlay/popup returning to `A` never clones `A` into 3 spans
    popup_b = np.full((360, 640, 3), 255, dtype=np.uint8)
    cv2.rectangle(popup_b, (60, 60), (580, 300), (30, 30, 30), -1)
    cv2.putText(popup_b, "TRANSIENT ALERT MODAL", (95, 190), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (245, 245, 245), 2)

    vid_aba = _encode_raw_frames(
        tmp_path / "sandwich_aba.mp4",
        [base_s] * (5 * fps) + [popup_b] * int(1.5 * fps) + [base_s] * (5 * fps),
        fps=fps,
    )
    aba_speech = [Sentence(5.0, 6.5, "Look at this slide showing the transient alert modal popup.")]
    shown_aba = list(
        SectionsEngine(use_attention=True).capture(
            vid_aba, duration_s=11.5, work=tmp_path / "w_aba", ocr=ocr,
            progress=lambda *a: None, log=lambda *a: None, speech=aba_speech,
        ).shown
    )
    assert len(shown_aba) == 1
    assert "ingestion" in words_of(shown_aba[0].text or "")
