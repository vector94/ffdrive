"""Scaled dot-product self-attention and speech-to-screen cross-attention for `sections`.

Implements three training-free, pure-NumPy attention mechanisms inspired by Vaswani et al. (2017):
1. **Windowed Temporal Self-Attention** over `2 fps` layout embeddings to score slow cross-dissolves and transitions
   while steering keyframe selection away from mid-transition ghost frames (`O(N)` sliding window, `O(1)` frame RAM).
2. **Speech-to-Screen Cross-Attention** (`Queries = spoken sentences`, `Keys/Values = visual spans & brief holds`)
   with Gaussian temporal bias to rescue brief spoken-grounded slides and separate distinct spoken topics.
3. **Multi-Head Non-Local Span Self-Attention** (`Spatial`, `Chromatic`, `Lexical` heads) to propagate completed
   slide values backward across long speaker/demo interludes without collapsing intervening spans.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import cv2
import numpy as np

from ffdrive.core.models import Sentence
from ffdrive.core.words import words_of
from ffdrive.engines.video.sections.session import cells_differ

if TYPE_CHECKING:
    from ffdrive.engines.video.sections.stretches import SpanCandidate
    from ffdrive.engines.video.sections.timeline import TimelineTensors

TEXT_DIM = 256
TIMELINE_KEY_DIM = 64
SPATIAL_HEAD_DIM = 64
CHROMA_HEAD_DIM = 48

_STOPWORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "have", "are", "was", "were",
    "will", "would", "could", "should", "about", "into", "your", "they", "them", "their",
    "what", "when", "where", "which", "there", "been", "being", "just", "very", "also",
    "than", "then", "some", "more", "most", "other", "such", "only", "over", "after",
    "before", "because", "while", "going", "know", "like", "make", "made", "well",
})

_DEICTIC_RE = re.compile(
    r"\b(?:"
    r"on\s+(?:this|the)\s+(?:slide|screen|chart|diagram|graph|table|page|figure)"
    r"|look(?:ing)?\s+at\s+(?:this|the)\s+(?:slide|chart|diagram|graph|table|architecture|pipeline|code)"
    r"|(?:this|here\s+is\s+the)\s+(?:slide|chart|diagram|graph|flowchart|architecture|table|formula)"
    r"|as\s+(?:shown|you\s+can\s+see|we\s+see)\s+(?:here|on\s+screen|in\s+this)"
    r")\b",
    re.IGNORECASE,
)


def scaled_dot_product_attention(
    q: np.ndarray,
    k: np.ndarray,
    v: np.ndarray | None = None,
    *,
    bias: np.ndarray | None = None,
    scale: float | None = None,
) -> tuple[np.ndarray, np.ndarray | None]:
    """Vaswani et al. (2017) `softmax(Q K^T / sqrt(d_k) + bias) V` with stable masked softmax."""
    if q.size == 0 or k.size == 0:
        weights = np.zeros((q.shape[0], k.shape[0]), dtype=np.float32)
        out = np.zeros((q.shape[0], v.shape[1]), dtype=np.float32) if v is not None else None
        return weights, out

    qf = np.asarray(q, dtype=np.float32)
    kf = np.asarray(k, dtype=np.float32)
    d_k = max(1, qf.shape[-1])
    eff_scale = float(scale) if scale is not None else (1.0 / math.sqrt(float(d_k)))

    scores = (qf @ kf.T) * eff_scale
    if bias is not None:
        scores = scores + np.asarray(bias, dtype=np.float32)

    row_max = np.max(scores, axis=-1, keepdims=True)
    all_neg_inf = ~np.isfinite(row_max)
    safe_max = np.where(all_neg_inf, 0.0, row_max)
    shifted = scores - safe_max
    exp_s = np.where(np.isfinite(scores), np.exp(np.clip(shifted, -60.0, 0.0)), 0.0)
    denom = np.sum(exp_s, axis=-1, keepdims=True)
    weights = np.where(denom > 1e-12, exp_s / np.maximum(denom, 1e-12), 0.0).astype(np.float32)

    if v is None:
        return weights, None
    vf = np.asarray(v, dtype=np.float32)
    return weights, (weights @ vf).astype(np.float32)


def _l2_normalize_rows(mat: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(mat, axis=-1, keepdims=True)
    return np.where(norms > 1e-7, mat / np.maximum(norms, 1e-7), 0.0).astype(np.float32)


# --- 1. Windowed Temporal Self-Attention on the 2 fps Timeline ---------------------------------


def compute_timeline_self_attention(
    frames,
    overlay_mask: np.ndarray,
    caption_band_mask: np.ndarray,
    blank_step: np.ndarray,
    *,
    fps: float = 2.0,
    chunk_size: int = 64,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute `(frame_keys, attn_novelty)` via local windowed scaled dot-product self-attention.

    - `frame_keys`: `(N, 64)` unit-norm structural layout descriptors outside dynamic overlays.
    - `attn_novelty`: `(N,)` in `[0, 1]`, peaking sharply at both hard cuts and multi-second cross-dissolves
      while staying near `0` on steady slides and unstructured continuous motion.
    """
    n, th, tw = frames.shape
    keys = np.zeros((n, TIMELINE_KEY_DIM), dtype=np.float32)
    novelty = np.zeros(n, dtype=np.float32)
    if n < 4 or th < 8 or tw < 8:
        return keys, novelty

    gh, gw = overlay_mask.shape[1], overlay_mask.shape[2]
    k3 = np.ones((3, 3), np.uint8)

    for c0 in range(0, n, chunk_size):
        c1 = min(n, c0 + chunk_size)
        sub = frames[c0:c1]
        for idx in range(c0, c1):
            if blank_step[idx]:
                continue
            fr = sub[idx - c0]
            ov = overlay_mask[min(len(overlay_mask) - 1, idx)] | caption_band_mask
            if ov.any():
                ov_dil = cv2.dilate(ov.astype(np.uint8), k3)
                ov_8x8 = cv2.resize(ov_dil, (8, 8), interpolation=cv2.INTER_AREA) > 0.35
            else:
                ov_8x8 = None

            small_luma = cv2.resize(fr, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
            gx = np.abs(cv2.Sobel(small_luma, cv2.CV_32F, 1, 0, ksize=3))
            gy = np.abs(cv2.Sobel(small_luma, cv2.CV_32F, 0, 1, ksize=3))
            edge_8x8 = cv2.resize(gx + gy, (8, 8), interpolation=cv2.INTER_AREA)
            luma_8x8 = cv2.resize(small_luma, (8, 8), interpolation=cv2.INTER_AREA)
            feat = 0.65 * (edge_8x8 / (float(edge_8x8.mean()) + 8.0)) + 0.35 * (
                (luma_8x8 - float(luma_8x8.mean())) / (float(luma_8x8.std()) + 12.0)
            )
            if ov_8x8 is not None and int((~ov_8x8).sum()) >= 16:
                feat = np.where(ov_8x8, 0.0, feat)
            vec = feat.ravel().astype(np.float32)
            vec -= float(vec.mean())
            keys[idx] = vec

    # Scale unit vectors by sqrt(d_k) so Q K^T / sqrt(d_k) = sqrt(d_k) * cos(q, k) (sharp softmax temperature)
    unit_keys = _l2_normalize_rows(keys)
    scaled_qk = unit_keys * math.sqrt(float(TIMELINE_KEY_DIM))

    w = max(3, int(round(2.5 * fps)))
    if n < 2 * w + 1:
        return unit_keys, novelty

    for t in range(w, n - w):
        win_qk = scaled_qk[t - w : t + w]
        valid = np.linalg.norm(unit_keys[t - w : t + w], axis=-1) > 0.5
        if int(valid[:w].sum()) < 2 or int(valid[w:].sum()) < 2:
            continue
        attn, _ = scaled_dot_product_attention(win_qk, win_qk)
        past_to_past = float(attn[:w, :w].sum(axis=1).mean())
        fut_to_fut = float(attn[w:, w:].sum(axis=1).mean())
        past_to_fut = float(attn[:w, w:].sum(axis=1).mean())
        fut_to_past = float(attn[w:, :w].sum(axis=1).mean())

        # Verify intra-plateau coherence so chaotic continuous motion does not look like a two-slide dissolve
        past_mean = unit_keys[t - w : t][valid[:w]].mean(axis=0)
        fut_mean = unit_keys[t : t + w][valid[w:]].mean(axis=0)
        p_coh = float(np.linalg.norm(past_mean))
        f_coh = float(np.linalg.norm(fut_mean))
        if min(p_coh, f_coh) < 0.82:
            continue
        cos_across = float(np.dot(past_mean, fut_mean) / max(1e-7, p_coh * f_coh))
        checker = max(0.0, 0.5 * (past_to_past + fut_to_fut) - 0.5 * (past_to_fut + fut_to_past))
        novelty[t] = float(np.clip(checker * max(0.0, 1.0 - cos_across) * 2.2, 0.0, 1.0))

    return unit_keys, novelty


# --- 2. Speech-to-Screen Cross-Attention (Queries = Speech, Keys/Values = Screen) --------------


def _token_features(text: str) -> list[str]:
    """Content words plus character 3/4-grams so OCR typos ('evaluatlon' vs 'evaluation') still align."""
    feats: list[str] = []
    for w in words_of(text):
        if len(w) < 2 or w in _STOPWORDS:
            continue
        feats.append(f"w:{w}")
        if len(w) >= 4:
            feats.append(f"p:{w[:4]}")
        padded = f"<{w}>"
        for i in range(len(padded) - 2):
            feats.append(f"g3:{padded[i : i + 3]}")
        if len(padded) >= 5:
            for i in range(len(padded) - 3):
                feats.append(f"g4:{padded[i : i + 4]}")
    return feats


def _hash_slot_and_sign(feat: str, dim: int = TEXT_DIM) -> tuple[int, float]:
    digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=4).digest()
    h = int.from_bytes(digest, "little")
    slot = h % dim
    sign = 1.0 if ((h >> 16) & 1) == 0 else -1.0
    return slot, sign


def embed_texts_idf(texts: Sequence[str], *, dim: int = TEXT_DIM) -> np.ndarray:
    """CountSketch IDF-weighted embedding matrix `(len(texts), dim)` in pure NumPy (`O(total_tokens)`)."""
    n_docs = len(texts)
    if n_docs == 0:
        return np.zeros((0, dim), dtype=np.float32)

    doc_feats = [_token_features(t) for t in texts]
    df: dict[str, int] = {}
    for feats in doc_feats:
        for f in set(feats):
            df[f] = df.get(f, 0) + 1

    mat = np.zeros((n_docs, dim), dtype=np.float32)
    slot_cache: dict[str, tuple[int, float]] = {}
    for row_idx, feats in enumerate(doc_feats):
        if not feats:
            continue
        tf: dict[str, int] = {}
        for f in feats:
            tf[f] = tf.get(f, 0) + 1
        for f, cnt in tf.items():
            cached = slot_cache.get(f)
            if cached is None:
                cached = _hash_slot_and_sign(f, dim)
                slot_cache[f] = cached
            slot, sign = cached
            idf = math.log((1.0 + n_docs) / (1.0 + df.get(f, 1))) + 1.0
            weight = (1.0 + math.log(float(cnt))) * idf * (1.0 if f.startswith("w:") else 0.78)
            mat[row_idx, slot] += sign * weight

    return _l2_normalize_rows(mat)


def _interval_distance(t_s: float, start_s: float, end_s: float) -> float:
    if t_s < start_s:
        return start_s - t_s
    if t_s > end_s:
        return t_s - end_s
    return 0.0


@dataclass(frozen=True)
class CrossAttentionProfile:
    """Bidirectional cross-attention summary between spoken sentences and visual spans."""

    span_grounding: np.ndarray  # (M,) attention mass received from spoken queries
    span_spoken_ctx: np.ndarray  # (M, TEXT_DIM) attended spoken value vector per visual span
    s2v_weights: np.ndarray  # (S, M) sentence-queries attending over visual-keys


def compute_speech_screen_cross_attention(
    speech: Sequence[Sentence],
    span_intervals: Sequence[tuple[float, float]],
    span_texts: Sequence[str],
    *,
    sigma_s: float = 4.0,
) -> CrossAttentionProfile:
    """Compute bidirectional scaled dot-product cross-attention between `speech` and visual spans."""
    s_cnt = len(speech)
    m_cnt = len(span_intervals)
    if s_cnt == 0 or m_cnt == 0:
        return CrossAttentionProfile(
            span_grounding=np.zeros(m_cnt, dtype=np.float32),
            span_spoken_ctx=np.zeros((m_cnt, TEXT_DIM), dtype=np.float32),
            s2v_weights=np.zeros((s_cnt, m_cnt), dtype=np.float32),
        )

    s_texts = [s.text for s in speech]
    joint = embed_texts_idf([*s_texts, *span_texts], dim=TEXT_DIM)
    q_speech = joint[:s_cnt]
    k_screen = joint[s_cnt:]

    # Scale by sqrt(D) * temperature_gain so semantic matches sharpen attention above the Gaussian time prior
    scale_gain = 6.0 * math.sqrt(float(TEXT_DIM))
    time_bias = np.empty((s_cnt, m_cnt), dtype=np.float32)
    inv_2sig2 = 1.0 / (2.0 * sigma_s * sigma_s)
    deictic_boost = np.ones(s_cnt, dtype=np.float32)

    for si, sent in enumerate(speech):
        t_mid = 0.5 * (float(sent.start_s) + float(sent.end_s))
        if _DEICTIC_RE.search(sent.text):
            deictic_boost[si] = 1.6
        for mi, ( c0, c1 ) in enumerate(span_intervals):
            dt = _interval_distance(t_mid, c0, c1)
            time_bias[si, mi] = -(dt * dt) * inv_2sig2

    # 1. Sentence Queries -> Visual Keys
    s2v_weights, _ = scaled_dot_product_attention(
        q_speech * scale_gain,
        k_screen,
        bias=time_bias,
    )
    grounding = (deictic_boost @ s2v_weights).astype(np.float32)

    # 2. Visual Queries -> Sentence Keys/Values (Attended Spoken Context per Visual Span)
    v2s_weights, spoken_ctx = scaled_dot_product_attention(
        k_screen * scale_gain,
        q_speech,
        q_speech,
        bias=time_bias.T,
    )
    assert spoken_ctx is not None
    return CrossAttentionProfile(
        span_grounding=grounding,
        span_spoken_ctx=_l2_normalize_rows(spoken_ctx),
        s2v_weights=s2v_weights,
    )


@dataclass(frozen=True)
class BriefTimelineHold:
    """A brief (`1.25s..min_stretch_s`) settled interval on the timeline not yet captured as its own slide."""

    start_s: float
    end_s: float
    seen_s: float
    frame_idx: int


def find_uncovered_brief_holds(
    tt: TimelineTensors,
    existing_spans: Sequence[SpanCandidate],
    speech: Sequence[Sentence],
    *,
    min_hold_s: float = 1.25,
    max_hold_s: float = 3.2,
) -> list[BriefTimelineHold]:
    """Locate brief (`min_hold_s..max_hold_s`) settled screen plateaus that coincide with active speech."""
    if not speech or len(tt.frames) < 4:
        return []

    step_s = tt.step_s
    min_steps = max(2, int(round(min_hold_s / step_s)))
    max_steps = max(min_steps + 1, int(round(max_hold_s / step_s)) + 1)
    m_steps = tt.cell_score.shape[0]
    k3 = np.ones((3, 3), np.uint8)
    gate = np.float16(tt.thresh)

    # Identify steps where the non-overlay canvas stays still
    still_step = np.zeros(m_steps, dtype=bool)
    for s in range(m_steps):
        if tt.blank_step[s] or tt.blank_step[min(len(tt.blank_step) - 1, s + 1)]:
            continue
        ov = cv2.dilate((tt.overlay_mask[min(len(tt.overlay_mask) - 1, s)] | tt.caption_band_mask).astype(np.uint8), k3) > 0
        if int(((tt.cell_score[s] >= gate) & (~ov)).sum()) == 0:
            still_step[s] = True

    holds: list[BriefTimelineHold] = []
    i = 0
    while i < m_steps:
        if not still_step[i]:
            i += 1
            continue
        j = i + 1
        while j < m_steps and still_step[j]:
            j += 1
        n_hold_frames = (j - i) + 1  # steps i..j-1 keep frames i..j identical
        if min_steps <= n_hold_frames <= max_steps:
            h_start = i * step_s
            h_end = min(len(tt.frames) * step_s, (j + 0.5) * step_s)
            # Only inspect holds where at least one spoken sentence overlaps [h_start - 0.8, h_end + 0.8]
            if any(sent.end_s >= h_start - 0.8 and sent.start_s <= h_end + 0.8 and sent.text.strip() for sent in speech):
                mid_fi = min(len(tt.frames) - 1, (i + j) // 2)
                # Skip if already represented by a short dedicated span or identical to enclosing span's frame_key
                already_distinct = False
                for sp in existing_spans:
                    if sp.kind in ("blank", "camera_people"):
                        continue
                    ov_s = min(sp.end_s, h_end) - max(sp.start_s, h_start)
                    if ov_s <= 0.0:
                        continue
                    # If an existing slide span already covers just this brief window (< 4.5s), no rescue needed
                    if (sp.end_s - sp.start_s) <= max_hold_s + 1.0:
                        already_distinct = True
                        break
                    sp_fi = max(0, min(len(tt.frames) - 1, int(round(0.5 * (sp.start_s + sp.end_s) * tt.fps))))
                    ov_pair = (
                        tt.overlay_mask[min(len(tt.overlay_mask) - 1, mid_fi)]
                        | tt.overlay_mask[min(len(tt.overlay_mask) - 1, sp_fi)]
                        | tt.caption_band_mask
                    )
                    if not cells_differ(tt.frames[mid_fi], tt.frames[sp_fi], ov_pair, tt.thresh, tt.px_delta):
                        already_distinct = True
                        break
                if not already_distinct:
                    holds.append(BriefTimelineHold(h_start, h_end, j * step_s, mid_fi))
        i = j
    return holds


def should_rescue_hold_by_cross_attention(
    hold_start_s: float,
    hold_end_s: float,
    hold_text: str,
    speech: Sequence[Sentence],
    neighbor_texts: Sequence[str],
) -> tuple[bool, float]:
    """Decide via scaled dot-product cross-attention whether `speech` grounds a brief visual hold `[hold_start_s, hold_end_s]`."""
    local_sents = [
        s for s in speech
        if s.end_s >= hold_start_s - 1.0 and s.start_s <= hold_end_s + 1.2 and s.text.strip()
    ]
    if not local_sents:
        return False, 0.0

    hold_words = [w for w in words_of(hold_text) if len(w) >= 3 and w not in _STOPWORDS]
    has_deictic = any(_DEICTIC_RE.search(s.text) for s in local_sents)

    # Purely graphical diagram with explicit spoken visual pointer ("look at this diagram")
    if not hold_words:
        return (True, 0.85) if has_deictic else (False, 0.0)

    # Build Cross-Attention competition: local spoken queries attend over [hold_key, *neighbor_keys]
    cand_texts = [hold_text, *[t for t in neighbor_texts if t.strip()]]
    joint = embed_texts_idf([*(s.text for s in local_sents), *cand_texts], dim=TEXT_DIM)
    q_s = joint[: len(local_sents)]
    k_c = joint[len(local_sents) :]

    raw_cos = q_s @ k_c.T  # (S_local, 1 + N_neighbors)
    best_hold_cos = float(raw_cos[:, 0].max())
    best_nb_cos = float(raw_cos[:, 1:].max()) if k_c.shape[0] > 1 else 0.0

    # Softmax competition across candidate visual keys
    attn, _ = scaled_dot_product_attention(q_s * (5.0 * math.sqrt(float(TEXT_DIM))), k_c)
    hold_win_prob = float(attn[:, 0].max())

    # Also check direct content-word grounding not present on neighbors
    nb_vocab = {w for nt in neighbor_texts for w in words_of(nt) if len(w) >= 3}
    spoken_vocab = {w for s in local_sents for w in words_of(s.text) if len(w) >= 3 and w not in _STOPWORDS}
    unique_hold_words = set(hold_words) - nb_vocab
    direct_overlap = len(unique_hold_words & spoken_vocab) >= 1 or any(
        uw[:5] == sw[:5] for uw in unique_hold_words if len(uw) >= 5 for sw in spoken_vocab if len(sw) >= 5
    )

    if has_deictic and (len(hold_words) >= 1 or best_hold_cos >= 0.08):
        return True, max(hold_win_prob, 0.80)
    if direct_overlap and best_hold_cos > best_nb_cos + 0.04 and hold_win_prob >= 0.45:
        return True, hold_win_prob
    if best_hold_cos >= 0.24 and best_hold_cos > best_nb_cos + 0.08 and hold_win_prob >= 0.58:
        return True, hold_win_prob
    return False, hold_win_prob


def cross_attention_blocks_merge(
    earlier: SpanCandidate,
    later: SpanCandidate,
    earlier_idx: int,
    later_idx: int,
    profile: CrossAttentionProfile | None,
    speech: Sequence[Sentence],
) -> bool:
    """Whether cross-attention shows `earlier` and `later` are distinct spoken topics that must not collapse."""
    if profile is None or not speech:
        return False
    if earlier_idx >= len(profile.span_grounding) or later_idx >= len(profile.span_grounding):
        return False

    we = set(words_of(earlier.text)) - _STOPWORDS
    wl = set(words_of(later.text)) - _STOPWORDS
    lost_words = {w for w in (we - wl) if len(w) >= 4}
    # Never block true additive builds where earlier's content stays on later!
    if len(lost_words) < 2:
        return False

    g_a = float(profile.span_grounding[earlier_idx])
    g_b = float(profile.span_grounding[later_idx])
    if g_a < 0.75 or g_b < 0.75:
        return False

    ctx_cos = float(np.dot(profile.span_spoken_ctx[earlier_idx], profile.span_spoken_ctx[later_idx]))
    if ctx_cos >= 0.28:
        return False

    # Confirm the speaker actually talked about `earlier`'s disappearing words during `earlier`
    e_spoken = {
        w
        for s in speech
        if s.end_s >= earlier.start_s - 0.5 and s.start_s <= earlier.end_s + 0.5
        for w in words_of(s.text)
        if len(w) >= 4
    }
    grounded_lost = any(
        lw in e_spoken or any(len(lw) >= 5 and len(sw) >= 5 and lw[:5] == sw[:5] for sw in e_spoken)
        for lw in lost_words
    )
    return grounded_lost


# --- 3. Multi-Head Non-Local Span Self-Attention (`Spatial` + `Chromatic` + `Lexical` Heads) ---


def _spatial_head_embedding(thumb_bgr: np.ndarray | None) -> np.ndarray:
    if thumb_bgr is None or thumb_bgr.size == 0:
        return np.zeros(SPATIAL_HEAD_DIM, dtype=np.float32)
    gray = cv2.cvtColor(thumb_bgr, cv2.COLOR_BGR2GRAY) if thumb_bgr.ndim == 3 else thumb_bgr
    small = cv2.resize(gray, (64, 64), interpolation=cv2.INTER_AREA).astype(np.float32)
    gx = np.abs(cv2.Sobel(small, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(small, cv2.CV_32F, 0, 1, ksize=3))
    edge_8x8 = cv2.resize(gx + gy, (8, 8), interpolation=cv2.INTER_AREA).ravel()
    norm = float(np.linalg.norm(edge_8x8))
    return (edge_8x8 / norm).astype(np.float32) if norm > 1e-6 else np.zeros(SPATIAL_HEAD_DIM, dtype=np.float32)


def _chroma_head_embedding(thumb_bgr: np.ndarray | None) -> np.ndarray:
    if thumb_bgr is None or thumb_bgr.size == 0:
        return np.zeros(CHROMA_HEAD_DIM, dtype=np.float32)
    bgr = thumb_bgr if thumb_bgr.ndim == 3 else cv2.cvtColor(thumb_bgr, cv2.COLOR_GRAY2BGR)
    hsv = cv2.cvtColor(cv2.resize(bgr, (64, 36), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2HSV)
    h_hist = cv2.calcHist([hsv], [0], None, [16], [0, 180]).ravel()
    s_hist = cv2.calcHist([hsv], [1], None, [16], [0, 256]).ravel()
    v_hist = cv2.calcHist([hsv], [2], None, [16], [0, 256]).ravel()
    feat = np.concatenate([h_hist, s_hist, v_hist]).astype(np.float32)
    norm = float(np.linalg.norm(feat))
    return (feat / norm).astype(np.float32) if norm > 1e-6 else np.zeros(CHROMA_HEAD_DIM, dtype=np.float32)


def compute_nonlocal_build_targets(
    spans: Sequence[SpanCandidate],
    *,
    max_gap_s: float = 180.0,
) -> list[tuple[int, int, float]]:
    """Multi-head causal-forward self-attention over `spans`, returning `(earlier_idx, later_idx, attn_weight)` candidates.

    Finds non-adjacent slide pairs `(i, j)` (`j >= i + 2`, e.g. separated by speaker camera or live demo interludes)
    where `i` strongly attends forward to `j` across Spatial, Chromatic, and Lexical heads.
    """
    slide_indices = [
        idx for idx, sp in enumerate(spans)
        if sp.kind in ("slide", "slide_with_motion") and sp.thumb_bgr is not None
    ]
    m = len(slide_indices)
    if m < 2:
        return []

    q_spatial = np.stack([_spatial_head_embedding(spans[idx].thumb_bgr) for idx in slide_indices])
    q_chroma = np.stack([_chroma_head_embedding(spans[idx].thumb_bgr) for idx in slide_indices])
    q_lex = embed_texts_idf([spans[idx].text for idx in slide_indices], dim=TEXT_DIM)

    # Multi-head scaled dot-product logits averaged across active heads + logarithmic relative-time decay
    sim_spatial = q_spatial @ q_spatial.T
    sim_chroma = q_chroma @ q_chroma.T
    has_lex = np.linalg.norm(q_lex, axis=-1) > 0.5
    sim_lex = q_lex @ q_lex.T

    logits = np.full((m, m), -np.inf, dtype=np.float32)
    for a in range(m):
        idx_a = slide_indices[a]
        sp_a = spans[idx_a]
        for b in range(a + 1, m):
            idx_b = slide_indices[b]
            sp_b = spans[idx_b]
            gap_s = sp_b.start_s - sp_a.end_s
            if gap_s > max_gap_s:
                break
            if has_lex[a] and has_lex[b]:
                mh_sim = 0.40 * float(sim_spatial[a, b]) + 0.25 * float(sim_chroma[a, b]) + 0.35 * float(sim_lex[a, b])
            else:
                mh_sim = 0.60 * float(sim_spatial[a, b]) + 0.40 * float(sim_chroma[a, b])
            time_decay = 0.18 * math.log1p(max(0.0, gap_s) / 15.0)
            logits[a, b] = 6.0 * mh_sim - time_decay

    # Row-wise softmax over future slide candidates (causal-forward attention)
    row_max = np.max(logits, axis=-1, keepdims=True)
    valid_row = np.isfinite(row_max)
    safe_max = np.where(valid_row, row_max, 0.0)
    exp_l = np.where(np.isfinite(logits), np.exp(np.clip(logits - safe_max, -60.0, 0.0)), 0.0)
    denom = np.sum(exp_l, axis=-1, keepdims=True)
    attn = np.where(denom > 1e-12, exp_l / np.maximum(denom, 1e-12), 0.0)

    candidates: list[tuple[int, int, float]] = []
    for a in range(m - 1):
        # Consider non-adjacent spans in `spans` (separated by speaker/demo/blank or cutaway)
        best_b = -1
        best_w = 0.0
        for b in range(a + 1, m):
            if slide_indices[b] < slide_indices[a] + 2:
                continue
            w = float(attn[a, b])
            if w > best_w:
                best_w = w
                best_b = b
        if best_b != -1 and best_w >= 0.35:
            idx_a, idx_b = slide_indices[a], slide_indices[best_b]
            raw_spatial = float(sim_spatial[a, best_b])
            if raw_spatial >= 0.68:
                candidates.append((idx_a, idx_b, best_w))
    return candidates
