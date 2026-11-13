"""Research-backed temporal self-attention and dustbin/differential cross-attention for `sections`.

Implements three training-free, pure-NumPy attention mechanisms grounded in peer-reviewed literature:
1. **Gaussian-Tapered Foote Self-Attention** (`Vaswani et al. 2017` + `Foote 2000`) over `2 fps` non-overlay layout keys
   to localize slow cross-dissolves and coherent full-screen slide cutaways without shifting hard-cut boundaries (`O(N)` time).
2. **Dustbin & Differential Speech-to-Screen Cross-Attention** (`Sarlin et al. CVPR 2020 SuperGlue` null-sink token +
   `Miller 2023 Softmax-1` + `Ye et al. ICLR 2025 Differential Transformer` common-mode noise cancellation) over
   full-recording Corpus-IDF embeddings to rescue brief spoken-grounded slides without forced-choice softmax hallucinations.
3. **Multi-Head Non-Local Span Self-Attention** (`Spatial`, `Chromatic`, `Lexical` heads) to propagate completed slide
   values backward across speaker or live-demo cutaways while preserving intervening spans (`MaViLS` monotonic integrity).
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
    "here", "right", "now", "want", "need", "every", "these", "those", "does", "into",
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
    sink_logit: float | None = None,
) -> tuple[np.ndarray, np.ndarray | None]:
    """Scaled dot-product attention with optional null/dustbin sink logit (`Sarlin et al. 2020`; `Miller 2023`).

    When `sink_logit` is provided, appends a virtual null-key column with pre-softmax score `sink_logit`, allowing
    ungrounded queries to route attention mass to the sink (`sum_j P[i, j] < 1`) instead of hallucinating alignment.
    """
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

    if sink_logit is not None:
        sink_col = np.full((scores.shape[0], 1), float(sink_logit), dtype=np.float32)
        aug_scores = np.concatenate([scores, sink_col], axis=1)
        row_max = np.max(aug_scores, axis=-1, keepdims=True)
        safe_max = np.where(np.isfinite(row_max), row_max, 0.0)
        exp_aug = np.where(np.isfinite(aug_scores), np.exp(np.clip(aug_scores - safe_max, -60.0, 0.0)), 0.0)
        denom = np.sum(exp_aug, axis=-1, keepdims=True)
        aug_weights = np.where(denom > 1e-12, exp_aug / np.maximum(denom, 1e-12), 0.0).astype(np.float32)
        weights = aug_weights[:, :-1]
    else:
        row_max = np.max(scores, axis=-1, keepdims=True)
        safe_max = np.where(np.isfinite(row_max), row_max, 0.0)
        exp_s = np.where(np.isfinite(scores), np.exp(np.clip(scores - safe_max, -60.0, 0.0)), 0.0)
        denom = np.sum(exp_s, axis=-1, keepdims=True)
        weights = np.where(denom > 1e-12, exp_s / np.maximum(denom, 1e-12), 0.0).astype(np.float32)

    if v is None:
        return weights, None
    vf = np.asarray(v, dtype=np.float32)
    return weights, (weights @ vf).astype(np.float32)


def _l2_normalize_rows(mat: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(mat, axis=-1, keepdims=True)
    return np.where(norms > 1e-7, mat / np.maximum(norms, 1e-7), 0.0).astype(np.float32)


# --- 1. Gaussian-Tapered Foote Self-Attention on the 2 fps Timeline -----------------------------


def _foote_gaussian_checkerboard(half_w: int) -> tuple[np.ndarray, np.ndarray]:
    """Build normalized 2D Gaussian-tapered intra-quadrant and cross-quadrant weights (`Foote 2000`)."""
    size = 2 * half_w
    coords = np.arange(size, dtype=np.float32) - (half_w - 0.5)
    uu, vv = np.meshgrid(coords, coords, indexing="ij")
    sigma = max(1.2, 0.52 * float(half_w))
    gauss = np.exp(-(uu * uu + vv * vv) / (2.0 * sigma * sigma)).astype(np.float32)
    same_side = ((uu < 0.0) & (vv < 0.0)) | ((uu > 0.0) & (vv > 0.0))
    pos_w = np.where(same_side, gauss, 0.0)
    neg_w = np.where(~same_side, gauss, 0.0)
    pos_sum = float(pos_w.sum())
    neg_sum = float(neg_w.sum())
    if pos_sum > 1e-7:
        pos_w /= pos_sum
    if neg_sum > 1e-7:
        neg_w /= neg_sum
    return pos_w, neg_w


def compute_timeline_self_attention(
    frames,
    overlay_mask: np.ndarray,
    caption_band_mask: np.ndarray,
    blank_step: np.ndarray,
    *,
    fps: float = 2.0,
    chunk_size: int = 64,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute `(frame_keys, attn_novelty, plateau_coherence)` via Gaussian-tapered self-attention (`Foote 2000`).

    - `frame_keys`: `(N, 64)` unit-norm structural layout descriptors outside dynamic overlays.
    - `attn_novelty`: `(N,)` in `[0, 1]`, peaking sharply at the midpoint of dissolves and cuts without box ringing.
    - `plateau_coherence`: `(N,)` in `[0, 1]`, measuring local structural self-similarity around frame `t`.
    """
    n, th, tw = frames.shape
    keys = np.zeros((n, TIMELINE_KEY_DIM), dtype=np.float32)
    novelty = np.zeros(n, dtype=np.float32)
    coherence = np.zeros(n, dtype=np.float32)
    if n < 4 or th < 8 or tw < 8:
        return keys, novelty, coherence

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

    unit_keys = _l2_normalize_rows(keys)
    valid_key = np.linalg.norm(unit_keys, axis=-1) > 0.5
    scaled_qk = unit_keys * math.sqrt(float(TIMELINE_KEY_DIM))

    # Local plateau coherence in a tight +-1.0s neighborhood
    coh_r = max(1, int(round(1.0 * fps)))
    for t in range(n):
        if not valid_key[t]:
            continue
        lo_c, hi_c = max(0, t - coh_r), min(n, t + coh_r + 1)
        sub_v = valid_key[lo_c:hi_c]
        if int(sub_v.sum()) >= 2:
            coherence[t] = float(np.linalg.norm(unit_keys[lo_c:hi_c][sub_v].mean(axis=0)))

    w = max(3, int(round(2.5 * fps)))
    if n < 2 * w + 1:
        return unit_keys, novelty, coherence

    pos_kernel, neg_kernel = _foote_gaussian_checkerboard(w)
    for t in range(w, n - w):
        v_win = valid_key[t - w : t + w]
        if int(v_win[:w].sum()) < 2 or int(v_win[w:].sum()) < 2:
            continue
        win_qk = scaled_qk[t - w : t + w]
        attn, _ = scaled_dot_product_attention(win_qk, win_qk)

        past_mean = unit_keys[t - w : t][v_win[:w]].mean(axis=0)
        fut_mean = unit_keys[t : t + w][v_win[w:]].mean(axis=0)
        p_coh = float(np.linalg.norm(past_mean))
        f_coh = float(np.linalg.norm(fut_mean))
        if min(p_coh, f_coh) < 0.84:
            continue

        cos_across = float(np.dot(past_mean, fut_mean) / max(1e-7, p_coh * f_coh))
        # Tapered Foote correlation on row-normalized attention matrix (expected intra mass ~ 0.5/w per entry)
        foote_diff = max(0.0, float((attn * pos_kernel).sum() - (attn * neg_kernel).sum()) * float(2 * w))
        novelty[t] = float(np.clip(foote_diff * max(0.0, 1.0 - cos_across) * 2.4, 0.0, 1.0))

    return unit_keys, novelty, coherence


# --- 2. Dustbin & Differential Speech-to-Screen Cross-Attention --------------------------------


def _token_features(text: str, excluded_words: frozenset[str] = frozenset()) -> list[str]:
    """Content words plus character 3/4-grams so OCR typos ('evaluatlon' vs 'evaluation') still align."""
    feats: list[str] = []
    for w in words_of(text):
        if len(w) < 2 or w in _STOPWORDS or w in excluded_words:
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


@dataclass(frozen=True)
class CorpusIdfModel:
    """Recording-wide IDF model and ubiquitous deck-header stop-list for discriminative cross-attention."""

    n_docs: int
    df: dict[str, int]
    ubiquitous_words: frozenset[str]
    dim: int = TEXT_DIM

    @classmethod
    def fit(cls, speech_texts: Sequence[str], slide_texts: Sequence[str], *, dim: int = TEXT_DIM) -> CorpusIdfModel:
        non_empty_slides = [t for t in slide_texts if t.strip()]
        ub_words: set[str] = set()
        if len(non_empty_slides) >= 5:
            word_slide_df: dict[str, int] = {}
            for st in non_empty_slides:
                for w in set(words_of(st)):
                    if len(w) >= 2 and w not in _STOPWORDS:
                        word_slide_df[w] = word_slide_df.get(w, 0) + 1
            cutoff = max(3, int(math.ceil(0.32 * len(non_empty_slides))))
            ub_words = {w for w, cnt in word_slide_df.items() if cnt >= cutoff}

        ub_frozen = frozenset(ub_words)
        all_docs = [*speech_texts, *non_empty_slides]
        df: dict[str, int] = {}
        for doc in all_docs:
            for f in set(_token_features(doc, ub_frozen)):
                df[f] = df.get(f, 0) + 1
        return cls(n_docs=max(1, len(all_docs)), df=df, ubiquitous_words=ub_frozen, dim=dim)

    def embed(self, texts: Sequence[str], *, extra_excluded: frozenset[str] = frozenset()) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        excl = self.ubiquitous_words | extra_excluded
        mat = np.zeros((len(texts), self.dim), dtype=np.float32)
        slot_cache: dict[str, tuple[int, float]] = {}
        for row_idx, t in enumerate(texts):
            feats = _token_features(t, excl)
            if not feats:
                continue
            tf: dict[str, int] = {}
            for f in feats:
                tf[f] = tf.get(f, 0) + 1
            for f, cnt in tf.items():
                cached = slot_cache.get(f)
                if cached is None:
                    cached = _hash_slot_and_sign(f, self.dim)
                    slot_cache[f] = cached
                slot, sign = cached
                idf = math.log((1.0 + self.n_docs) / (1.0 + self.df.get(f, 1))) + 1.0
                weight = (1.0 + math.log(float(cnt))) * idf * (1.0 if f.startswith("w:") else 0.78)
                mat[row_idx, slot] += sign * weight
        return _l2_normalize_rows(mat)


def embed_texts_idf(texts: Sequence[str], *, dim: int = TEXT_DIM) -> np.ndarray:
    """CountSketch IDF-weighted embedding matrix `(len(texts), dim)` in pure NumPy (`O(total_tokens)`)."""
    if not texts:
        return np.zeros((0, dim), dtype=np.float32)
    return CorpusIdfModel.fit(texts, (), dim=dim).embed(texts)


def _interval_distance(t_s: float, start_s: float, end_s: float) -> float:
    if t_s < start_s:
        return start_s - t_s
    if t_s > end_s:
        return t_s - end_s
    return 0.0


@dataclass(frozen=True)
class CrossAttentionProfile:
    """Bidirectional dustbin-calibrated cross-attention summary between spoken sentences and visual spans."""

    span_grounding: np.ndarray  # (M,) non-sink attention mass received from spoken queries
    span_spoken_ctx: np.ndarray  # (M, TEXT_DIM) attended spoken value vector per visual span
    s2v_weights: np.ndarray  # (S, M) sentence-queries attending over visual-keys (rows sum to <= 1 with sink)


def compute_speech_screen_cross_attention(
    speech: Sequence[Sentence],
    span_intervals: Sequence[tuple[float, float]],
    span_texts: Sequence[str],
    *,
    sigma_s: float = 4.0,
) -> CrossAttentionProfile:
    """Compute bidirectional scaled dot-product cross-attention with calibrated null-sink (`Sarlin et al. 2020`)."""
    s_cnt = len(speech)
    m_cnt = len(span_intervals)
    if s_cnt == 0 or m_cnt == 0:
        return CrossAttentionProfile(
            span_grounding=np.zeros(m_cnt, dtype=np.float32),
            span_spoken_ctx=np.zeros((m_cnt, TEXT_DIM), dtype=np.float32),
            s2v_weights=np.zeros((s_cnt, m_cnt), dtype=np.float32),
        )

    s_texts = [s.text for s in speech]
    corpus = CorpusIdfModel.fit(s_texts, span_texts, dim=TEXT_DIM)
    q_speech = corpus.embed(s_texts)
    k_screen = corpus.embed(span_texts)

    temp_gain = 6.0
    scale_gain = temp_gain * math.sqrt(float(TEXT_DIM))
    # Null-sink logit at cosine = 0.06 (~1.0x CountSketch std 1/sqrt(256)) absorbs ungrounded chatter
    sink_logit = temp_gain * 0.06

    time_bias = np.empty((s_cnt, m_cnt), dtype=np.float32)
    inv_2sig2 = 1.0 / (2.0 * sigma_s * sigma_s)
    deictic_boost = np.ones(s_cnt, dtype=np.float32)

    for si, sent in enumerate(speech):
        t_mid = 0.5 * (float(sent.start_s) + float(sent.end_s))
        if _DEICTIC_RE.search(sent.text):
            deictic_boost[si] = 1.5
        for mi, (c0, c1) in enumerate(span_intervals):
            dt = _interval_distance(t_mid, c0, c1)
            time_bias[si, mi] = -(dt * dt) * inv_2sig2

    # 1. Sentence Queries -> Visual Keys + Null Sink
    s2v_weights, _ = scaled_dot_product_attention(
        q_speech * scale_gain,
        k_screen,
        bias=time_bias,
        sink_logit=sink_logit,
    )
    grounding = (deictic_boost @ s2v_weights).astype(np.float32)

    # 2. Visual Queries -> Sentence Keys/Values + Null Sink
    _, spoken_ctx = scaled_dot_product_attention(
        k_screen * scale_gain,
        q_speech,
        q_speech,
        bias=time_bias.T,
        sink_logit=sink_logit,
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
    min_steps = max(3, int(round(min_hold_s / step_s)))
    max_steps = max(min_steps + 1, int(round(max_hold_s / step_s)) + 1)
    m_steps = tt.cell_score.shape[0]
    k3 = np.ones((3, 3), np.uint8)
    gate = np.float16(tt.thresh)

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
        n_hold_frames = (j - i) + 1
        if min_steps <= n_hold_frames <= max_steps:
            h_start = i * step_s
            h_end = min(len(tt.frames) * step_s, (j + 0.5) * step_s)
            if (h_end - h_start) >= (min_hold_s - 0.05) and any(
                sent.end_s >= h_start - 0.6 and sent.start_s <= h_end + 0.8 and sent.text.strip()
                for sent in speech
            ):
                mid_fi = min(len(tt.frames) - 1, (i + j) // 2)
                already_distinct = False
                for sp in existing_spans:
                    if sp.kind in ("blank", "camera_people"):
                        continue
                    ov_s = min(sp.end_s, h_end) - max(sp.start_s, h_start)
                    if ov_s <= 0.0:
                        continue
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
    *,
    corpus_model: CorpusIdfModel | None = None,
) -> tuple[bool, float]:
    """Decide via Dustbin + Differential Cross-Attention (`Sarlin et al. 2020`; `Ye et al. 2025`) whether `speech` grounds `hold`."""
    local_sents = [
        s for s in speech
        if s.end_s >= hold_start_s - 0.8 and s.start_s <= hold_end_s + 1.0 and s.text.strip()
    ]
    if not local_sents:
        return False, 0.0

    corpus = corpus_model or CorpusIdfModel.fit([s.text for s in speech], [hold_text, *neighbor_texts], dim=TEXT_DIM)
    ub_words = corpus.ubiquitous_words

    hold_words = [w for w in words_of(hold_text) if len(w) >= 3 and w not in _STOPWORDS and w not in ub_words]
    has_deictic = any(_DEICTIC_RE.search(s.text) for s in local_sents)

    # Purely graphical diagram with explicit spoken visual pointer ("look at this diagram/slide")
    if not hold_words:
        return (True, 0.82) if (has_deictic and not hold_text.strip()) else (False, 0.0)

    nb_vocab = {w for nt in neighbor_texts for w in words_of(nt) if len(w) >= 3}
    novel_hold_words = [w for w in hold_words if w not in nb_vocab]
    if not novel_hold_words:
        return False, 0.0

    # Spoken words locally active around the brief hold
    spoken_vocab = {
        w for s in local_sents for w in words_of(s.text)
        if len(w) >= 3 and w not in _STOPWORDS and w not in ub_words
    }
    matched_novel = [
        uw for uw in set(novel_hold_words)
        if uw in spoken_vocab or any(len(uw) >= 5 and len(sw) >= 5 and uw[:5] == sw[:5] for sw in spoken_vocab)
    ]

    # Head 1 (Discriminative Novel Key) vs Head 2 (Common-Mode Neighbor Baseline) + Calibrated Dustbin (`z_sink`)
    q_s = corpus.embed([s.text for s in local_sents])
    # Embed novel tokens of `hold` (excluding neighbor vocabulary) so shared slide headers cannot win attention
    k_novel = corpus.embed([hold_text], extra_excluded=frozenset(nb_vocab))
    valid_nbs = [nt for nt in neighbor_texts if nt.strip()]
    k_nbs = corpus.embed(valid_nbs) if valid_nbs else np.zeros((0, TEXT_DIM), dtype=np.float32)

    temp_gain = 6.0
    scale_gain = temp_gain * math.sqrt(float(TEXT_DIM))
    # Calibrated null-sink at cosine = 0.22 (~3.5x CountSketch collision std 1/16) rejects off-slide chatter
    sink_logit = temp_gain * 0.22

    k_all = np.concatenate([k_novel, k_nbs], axis=0) if k_nbs.size > 0 else k_novel
    p_sig, _ = scaled_dot_product_attention(q_s * scale_gain, k_all, sink_logit=sink_logit)

    if k_nbs.size > 0:
        p_bg, _ = scaled_dot_product_attention(q_s * scale_gain, k_nbs, sink_logit=sink_logit)
        bg_mass = np.max(p_bg, axis=1)
    else:
        bg_mass = np.zeros(len(local_sents), dtype=np.float32)

    # Ye et al. (ICLR 2025) Differential Attention score canceling common-mode neighbor activation
    lambda_diff = 0.55
    diff_scores = p_sig[:, 0] - lambda_diff * bg_mass
    best_idx = int(np.argmax(diff_scores))
    diff_score = float(diff_scores[best_idx])
    win_prob = float(p_sig[best_idx, 0])
    novel_cos = float((q_s @ k_novel.T)[best_idx, 0])

    if has_deictic and len(matched_novel) >= 1 and win_prob >= 0.42:
        return True, max(win_prob, 0.80)
    if len(matched_novel) >= 2 and novel_cos >= 0.24 and diff_score >= 0.42:
        return True, win_prob
    if len(matched_novel) >= 1 and novel_cos >= 0.30 and diff_score >= 0.52 and win_prob >= 0.58:
        return True, win_prob
    return False, max(0.0, diff_score)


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
    if len(lost_words) < 2:
        return False

    g_a = float(profile.span_grounding[earlier_idx])
    g_b = float(profile.span_grounding[later_idx])
    if g_a < 0.75 or g_b < 0.75:
        return False

    ctx_cos = float(np.dot(profile.span_spoken_ctx[earlier_idx], profile.span_spoken_ctx[later_idx]))
    if ctx_cos >= 0.24:
        return False

    e_spoken = {
        w
        for s in speech
        if s.end_s >= earlier.start_s - 0.5 and s.start_s <= earlier.end_s + 0.5
        for w in words_of(s.text)
        if len(w) >= 4
    }
    l_spoken = {
        w
        for s in speech
        if s.end_s >= later.start_s - 0.5 and s.start_s <= later.end_s + 0.5
        for w in words_of(s.text)
        if len(w) >= 4
    }
    # Require `earlier`'s disappearing words to be spoken ONLY during `earlier` (not carried over into `later`)
    grounded_lost = [
        lw for lw in lost_words
        if (lw in e_spoken or any(len(lw) >= 5 and len(sw) >= 5 and lw[:5] == sw[:5] for sw in e_spoken))
        and lw not in l_spoken
    ]
    return len(grounded_lost) >= 2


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
    """Multi-head causal-forward self-attention over `spans`, returning `(earlier_idx, later_idx, attn_weight)` candidates."""
    slide_indices = [
        idx for idx, sp in enumerate(spans)
        if sp.kind in ("slide", "slide_with_motion") and sp.thumb_bgr is not None
    ]
    m = len(slide_indices)
    if m < 2:
        return []

    q_spatial = np.stack([_spatial_head_embedding(spans[idx].thumb_bgr) for idx in slide_indices])
    q_chroma = np.stack([_chroma_head_embedding(spans[idx].thumb_bgr) for idx in slide_indices])
    slide_txts = [spans[idx].text for idx in slide_indices]
    q_lex = CorpusIdfModel.fit((), slide_txts, dim=TEXT_DIM).embed(slide_txts)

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

    # Causal-forward softmax with calibrated sink so unrelated future slides don't win by default
    sink_col = np.full((m, 1), 6.0 * 0.55, dtype=np.float32)
    aug = np.concatenate([logits, sink_col], axis=1)
    row_max = np.max(aug, axis=-1, keepdims=True)
    safe_max = np.where(np.isfinite(row_max), row_max, 0.0)
    exp_l = np.where(np.isfinite(aug), np.exp(np.clip(aug - safe_max, -60.0, 0.0)), 0.0)
    denom = np.sum(exp_l, axis=-1, keepdims=True)
    attn = np.where(denom > 1e-12, exp_l / np.maximum(denom, 1e-12), 0.0)[:, :-1]

    candidates: list[tuple[int, int, float]] = []
    for a in range(m - 1):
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
            if float(sim_spatial[a, best_b]) >= 0.68:
                candidates.append((idx_a, idx_b, best_w))
    return candidates
