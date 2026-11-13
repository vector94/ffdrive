"""Stage 4 Multimodal Candidate Frame Judge (retains full un-truncated OCR text for JSON pairing)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

import cv2
import numpy as np

from ffdrive.engines.video.shotdecider.lab.contracts.schemas import (
    AcousticState,
    ApprovalGateMode,
    AudioEvidence,
    CandidateMoment,
    ChapterPlan,
    ExecutionPlan,
    OcrTextBox,
    ProposalTriggerKind,
    ScreenshotVerdict,
    SemanticIntent,
    SpatialHygieneMask,
)
from ffdrive.engines.video.shotdecider.lab.core.preview_algos import compute_graphic_structure_score
from ffdrive.engines.video.shotdecider.lab.core.proposer_algos import lookup_chapter_at

_TOKEN_SPLIT_RE = re.compile(r"[A-Za-z0-9.+-]{2,}|[\u4e00-\u9fff]{2,}")
_CLEAN_ALNUM_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")


@dataclass(slots=True)
class CandidateVisualEvidence:
    """Intermediate rich CV + OCR representation used by Judge and Dedup/Subsumption."""
    moment: CandidateMoment
    gate_mode: ApprovalGateMode
    graphic_score: float
    layout_text_score: float
    visual_carrier_score: float
    semantic_support_score: float
    anchor_corroboration_score: float
    penalty_score: float
    total_score: float
    provisional_verdict: ScreenshotVerdict
    audit_reason: str
    ocr_tokens: frozenset[str]
    ocr_snippet: str
    ocr_full_text: str
    matched_anchors: tuple[str, ...]
    ocr_box_count: int
    gray_small: np.ndarray
    edges_small: np.ndarray


def prepare_ocr_masked_image(
    cropped_bgr: np.ndarray,
    *,
    crop_norm: tuple[float, float, float, float],
    hygiene: SpatialHygieneMask,
    max_long_side: int = 960,
) -> np.ndarray:
    h, w = cropped_bgr.shape[:2]
    long_s = max(h, w)
    if long_s > max_long_side:
        sc = max_long_side / float(long_s)
        work = cv2.resize(
            cropped_bgr,
            (max(16, int(round(w * sc))), max(16, int(round(h * sc)))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        work = cropped_bgr.copy()

    wh, ww = work.shape[:2]
    cx0, cy0, cx1, cy1 = crop_norm
    cw = max(1e-4, cx1 - cx0)
    ch = max(1e-4, cy1 - cy0)

    if hygiene.mask_subtitle_band and hygiene.subtitle_band_y_norm is not None:
        sy0, sy1 = hygiene.subtitle_band_y_norm
        ry0 = max(0, int(round(((sy0 - 0.018 - cy0) / ch) * wh)))
        ry1 = min(wh, int(round(((sy1 + 0.018 - cy0) / ch) * wh)))
        if ry1 > ry0:
            fill_val = int(np.median(work[max(0, ry0 - 4) : min(wh, ry1 + 4), :]))
            work[ry0:ry1, :] = fill_val

    for wx0, wy0, wx1, wy1 in hygiene.corner_watermarks_norm:
        rx0 = max(0, int(round(((wx0 - 0.008 - cx0) / cw) * ww)))
        ry0 = max(0, int(round(((wy0 - 0.008 - cy0) / ch) * wh)))
        rx1 = min(ww, int(round(((wx1 + 0.008 - cx0) / cw) * ww)))
        ry1 = min(wh, int(round(((wy1 + 0.008 - cy0) / ch) * wh)))
        if rx1 > rx0 and ry1 > ry0 and (rx1 - rx0) * (ry1 - ry0) < ww * wh * 0.12:
            work[ry0:ry1, rx0:rx1] = 128

    return work


def extract_ocr_tokens_and_layout(
    boxes: Sequence[OcrTextBox],
    *,
    crop_norm: tuple[float, float, float, float],
    hygiene: SpatialHygieneMask,
) -> tuple[frozenset[str], str, str, float, int]:
    """Return `(tokens, short_snippet, full_text, layout_text_score, box_count)`."""
    cx0, cy0, cx1, cy1 = crop_norm
    cw = max(1e-4, cx1 - cx0)
    ch = max(1e-4, cy1 - cy0)

    valid_texts: list[str] = []
    tokens: set[str] = set()
    total_chars = 0
    total_area = 0.0
    distinct_y_lines: list[float] = []

    for b in boxes:
        if b.confidence < 0.58:
            continue
        bx0, by0, bx1, by1 = b.norm_box
        fy_center = cy0 + 0.5 * (by0 + by1) * ch
        fx_center = cx0 + 0.5 * (bx0 + bx1) * cw

        if hygiene.mask_subtitle_band and hygiene.subtitle_band_y_norm is not None:
            if (hygiene.subtitle_band_y_norm[0] - 0.015) <= fy_center <= (hygiene.subtitle_band_y_norm[1] + 0.015):
                continue

        in_wm = any(
            (wx0 - 0.01 <= fx_center <= wx1 + 0.01) and (wy0 - 0.01 <= fy_center <= wy1 + 0.01)
            for wx0, wy0, wx1, wy1 in hygiene.corner_watermarks_norm
        )
        if in_wm:
            continue

        txt = b.text.strip()
        clean_alnum = _CLEAN_ALNUM_RE.sub("", txt.lower())
        if not clean_alnum:
            continue

        valid_texts.append(txt)
        total_chars += len(clean_alnum)
        total_area += max(0.0, (bx1 - bx0) * (by1 - by0))

        by_mid = 0.5 * (by0 + by1)
        if all(abs(by_mid - prev_y) > 0.032 for prev_y in distinct_y_lines):
            distinct_y_lines.append(by_mid)

        for m in _TOKEN_SPLIT_RE.findall(txt):
            m_low = m.lower()
            if len(m_low) >= 4 and any("\u4e00" <= c <= "\u9fff" for c in m_low):
                for idx in range(len(m_low) - 1):
                    tokens.add(m_low[idx : idx + 2])
            tokens.add(m_low)

    box_count = len(valid_texts)
    if box_count == 0:
        return frozenset(), "", "", 0.0, 0

    char_term = min(1.0, total_chars / 75.0)
    area_term = min(1.0, total_area / 0.11)
    line_term = min(1.0, len(distinct_y_lines) / 4.0)
    raw_layout = 0.45 * max(char_term, 0.85 * area_term) + 0.35 * char_term + 0.20 * line_term
    if box_count == 1 and total_chars <= 7 and total_area < 0.018:
        raw_layout *= 0.25

    full_text = " | ".join(valid_texts)
    snippet = full_text[:107] + "..." if len(full_text) > 110 else full_text

    return frozenset(tokens), snippet, full_text, round(float(np.clip(raw_layout, 0.0, 1.0)), 4), box_count


def resolve_gate_mode(
    time_s: float,
    plan: ExecutionPlan,
    aud: AudioEvidence,
) -> ApprovalGateMode:
    if plan.directives.global_non_speech_mode:
        return ApprovalGateMode.NON_SPEECH_VISUAL

    for sp in aud.acoustic_spans:
        if sp.start_s <= time_s <= sp.end_s:
            if sp.state is AcousticState.PURE_BGM_OR_APPLAUSE:
                return ApprovalGateMode.PURE_BGM_STRICT
            if sp.state is AcousticState.SILENCE:
                return ApprovalGateMode.SILENCE_CARRYOVER
            return ApprovalGateMode.ACTIVE_SPEECH_FUSED

    return ApprovalGateMode.ACTIVE_SPEECH_FUSED


def compute_anchor_and_speech_corroboration(
    ocr_tokens: frozenset[str],
    ocr_full_lower: str,
    chapter: ChapterPlan,
    aud: AudioEvidence,
    time_s: float,
) -> tuple[float, tuple[str, ...]]:
    if not ocr_tokens and not ocr_full_lower:
        return 0.0, ()

    ocr_clean_joined = _CLEAN_ALNUM_RE.sub("", ocr_full_lower)
    matched: list[str] = []

    for anc in chapter.visual_anchors:
        a_clean = _CLEAN_ALNUM_RE.sub("", anc.lower())
        if len(a_clean) < 2:
            continue
        if a_clean in ocr_clean_joined or anc.lower() in ocr_tokens:
            matched.append(anc)

    nearby_speech = " ".join(
        u.text for u in aud.utterances if (time_s - 8.0) <= u.end_s and u.start_s <= (time_s + 4.0)
    ).lower()
    speech_clean = _CLEAN_ALNUM_RE.sub("", nearby_speech)

    token_hits = 0
    for tok in ocr_tokens:
        t_c = _CLEAN_ALNUM_RE.sub("", tok)
        if len(t_c) >= 3 and t_c in speech_clean:
            token_hits += 1
            if len(matched) < 5 and tok not in [m.lower() for m in matched]:
                matched.append(tok)

    anchor_score = min(1.0, 0.45 * len(matched) + 0.12 * token_hits)
    return round(anchor_score, 4), tuple(matched[:5])


def judge_single_candidate(
    moment: CandidateMoment,
    cropped_bgr: np.ndarray,
    ocr_boxes: Sequence[OcrTextBox],
    *,
    crop_norm: tuple[float, float, float, float],
    plan: ExecutionPlan,
    aud: AudioEvidence,
    native_short_side: int,
) -> CandidateVisualEvidence:
    hyg = plan.visual.hygiene
    gate_mode = resolve_gate_mode(moment.best_frame_s, plan, aud)
    chap = lookup_chapter_at(plan.chapters, moment.best_frame_s)

    gray_small = cv2.resize(cv2.cvtColor(cropped_bgr, cv2.COLOR_BGR2GRAY), (256, 144), interpolation=cv2.INTER_AREA)
    edges_small = cv2.Canny(gray_small, 50, 140) > 0

    luma_std = float(gray_small.std())
    if moment.sharpness_score < 0.08 or luma_std < 6.5:
        return CandidateVisualEvidence(
            moment=moment,
            gate_mode=gate_mode,
            graphic_score=0.0,
            layout_text_score=0.0,
            visual_carrier_score=0.0,
            semantic_support_score=0.0,
            anchor_corroboration_score=0.0,
            penalty_score=1.0,
            total_score=0.0,
            provisional_verdict=ScreenshotVerdict.REJECTED_LOW_EVIDENCE,
            audit_reason=f"Blank/fade/blur frame rejected (sharp={moment.sharpness_score:.2f}, std={luma_std:.1f})",
            ocr_tokens=frozenset(),
            ocr_snippet="",
            ocr_full_text="",
            matched_anchors=(),
            ocr_box_count=0,
            gray_small=gray_small,
            edges_small=edges_small,
        )

    if moment.chapter_intent is SemanticIntent.SETUP_FILLER:
        return CandidateVisualEvidence(
            moment=moment,
            gate_mode=gate_mode,
            graphic_score=0.0,
            layout_text_score=0.0,
            visual_carrier_score=0.0,
            semantic_support_score=0.0,
            anchor_corroboration_score=0.0,
            penalty_score=1.0,
            total_score=0.0,
            provisional_verdict=ScreenshotVerdict.REJECTED_FILLER,
            audit_reason=f"Suppressed SETUP_FILLER chapter ({chap.topic})",
            ocr_tokens=frozenset(),
            ocr_snippet="",
            ocr_full_text="",
            matched_anchors=(),
            ocr_box_count=0,
            gray_small=gray_small,
            edges_small=edges_small,
        )

    mapped_sub_band: tuple[float, float] | None = None
    if hyg.mask_subtitle_band and hyg.subtitle_band_y_norm is not None:
        ch = max(1e-4, crop_norm[3] - crop_norm[1])
        sy0 = float(np.clip((hyg.subtitle_band_y_norm[0] - crop_norm[1]) / ch, 0.0, 1.0))
        sy1 = float(np.clip((hyg.subtitle_band_y_norm[1] - crop_norm[1]) / ch, 0.0, 1.0))
        if sy1 > sy0:
            mapped_sub_band = (sy0, sy1)

    raw_graphic = compute_graphic_structure_score(
        cropped_bgr,
        canvas_norm=(0.0, 0.0, 1.0, 1.0),
        exclude_y_band_norm=mapped_sub_band,
    )
    ocr_tokens, ocr_snippet, ocr_full_text, layout_txt_score, box_count = extract_ocr_tokens_and_layout(
        ocr_boxes,
        crop_norm=crop_norm,
        hygiene=hyg,
    )

    if native_short_side <= 280 and box_count <= 1 and layout_txt_score < 0.08:
        graphic_score = round(raw_graphic * 0.45, 4)
    else:
        graphic_score = raw_graphic

    visual_carrier = round(
        float(
            np.clip(
                max(graphic_score, layout_txt_score) * 0.72
                + 0.28 * (0.5 * graphic_score + 0.5 * layout_txt_score),
                0.0,
                1.0,
            )
        ),
        4,
    )

    occ = moment.human_occlusion_ratio
    if occ >= 0.14 and layout_txt_score < 0.16 and graphic_score < 0.30:
        return CandidateVisualEvidence(
            moment=moment,
            gate_mode=gate_mode,
            graphic_score=graphic_score,
            layout_text_score=layout_txt_score,
            visual_carrier_score=visual_carrier,
            semantic_support_score=0.0,
            anchor_corroboration_score=0.0,
            penalty_score=round(occ, 4),
            total_score=round(visual_carrier * 0.3, 4),
            provisional_verdict=ScreenshotVerdict.REJECTED_LOW_EVIDENCE,
            audit_reason=f"On-camera speaker shot without slide/chart (occ={occ:.1%}, txt={layout_txt_score:.2f})",
            ocr_tokens=ocr_tokens,
            ocr_snippet=ocr_snippet,
            ocr_full_text=ocr_full_text,
            matched_anchors=(),
            ocr_box_count=box_count,
            gray_small=gray_small,
            edges_small=edges_small,
        )

    if gate_mode is ApprovalGateMode.NON_SPEECH_VISUAL:
        has_rich_catalog_card = (
            (graphic_score >= 0.28 and len(ocr_tokens) >= 2 and layout_txt_score >= 0.12)
            or (layout_txt_score >= 0.28 and len(ocr_tokens) >= 3)
            or (graphic_score >= 0.62 and plan.visual.visual_carrier_window_ratio >= 0.50)
        )
        penalty = round(0.5 * occ, 4)
        tot = round(float(np.clip(visual_carrier - penalty, 0.0, 1.0)), 4)
        if has_rich_catalog_card and tot >= 0.32 and plan.visual.visual_carrier_window_ratio >= 0.15:
            return CandidateVisualEvidence(
                moment=moment,
                gate_mode=gate_mode,
                graphic_score=graphic_score,
                layout_text_score=layout_txt_score,
                visual_carrier_score=visual_carrier,
                semantic_support_score=0.0,
                anchor_corroboration_score=0.0,
                penalty_score=penalty,
                total_score=tot,
                provisional_verdict=ScreenshotVerdict.ACCEPTED,
                audit_reason=f"Non-speech visual card passed (carrier={visual_carrier:.2f}, tokens={len(ocr_tokens)})",
                ocr_tokens=ocr_tokens,
                ocr_snippet=ocr_snippet,
                ocr_full_text=ocr_full_text,
                matched_anchors=(),
                ocr_box_count=box_count,
                gray_small=gray_small,
                edges_small=edges_small,
            )
        return CandidateVisualEvidence(
            moment=moment,
            gate_mode=gate_mode,
            graphic_score=graphic_score,
            layout_text_score=layout_txt_score,
            visual_carrier_score=visual_carrier,
            semantic_support_score=0.0,
            anchor_corroboration_score=0.0,
            penalty_score=penalty,
            total_score=tot,
            provisional_verdict=ScreenshotVerdict.REJECTED_LOW_EVIDENCE,
            audit_reason=f"Non-speech frame lacks structured card/text (carrier={visual_carrier:.2f}, tokens={len(ocr_tokens)})",
            ocr_tokens=ocr_tokens,
            ocr_snippet=ocr_snippet,
            ocr_full_text=ocr_full_text,
            matched_anchors=(),
            ocr_box_count=box_count,
            gray_small=gray_small,
            edges_small=edges_small,
        )

    corrob_score, matched_ancs = compute_anchor_and_speech_corroboration(
        ocr_tokens,
        ocr_full_text.lower(),
        chap,
        aud,
        moment.best_frame_s,
    )

    intent = moment.chapter_intent
    is_chat_dominated_video = (
        plan.dominant_intent is SemanticIntent.NARRATIVE_CHAT and len(aud.deictic_cues) == 0
    )

    if intent is SemanticIntent.KNOWLEDGE_SPEC:
        sem_support = 0.28
    elif intent is SemanticIntent.VISUAL_DEMO:
        sem_support = 0.08 if (is_chat_dominated_video and plan.visual.slide_text_salience < 0.15) else 0.30
    else:
        sem_support = 0.0

    if moment.trigger in (ProposalTriggerKind.HYBRID_ALIGNED, ProposalTriggerKind.SEMANTIC_DEMO_CUE):
        sem_support = round(min(0.38, sem_support + 0.08), 4)

    bgm_penalty = 0.16 if gate_mode is ApprovalGateMode.PURE_BGM_STRICT else 0.0
    occ_penalty = 0.35 * occ if occ >= 0.10 else 0.0
    penalty = round(bgm_penalty + occ_penalty, 4)

    demo_presence = 0.0
    if (
        intent is SemanticIntent.VISUAL_DEMO
        and not (is_chat_dominated_video and plan.visual.slide_text_salience < 0.15)
        and occ < 0.12
        and moment.sharpness_score >= 0.45
        and luma_std >= 18.0
    ):
        demo_presence = 0.26

    effective_carrier = max(visual_carrier, demo_presence)
    total_score = round(
        float(np.clip(0.58 * effective_carrier + sem_support + 0.20 * corrob_score - penalty, 0.0, 1.0)),
        4,
    )

    approved = False
    reason = ""

    if intent is SemanticIntent.NARRATIVE_CHAT:
        if (
            layout_txt_score >= 0.28
            and box_count >= 4
            and (graphic_score >= 0.20 or corrob_score >= 0.35)
            and occ < 0.15
        ):
            approved = True
            reason = f"Chart/table inside narrative chapter rescued by strong visual+anchor evidence ({total_score:.2f})"
        else:
            reason = f"Narrative/chat shot suppressed (txt={layout_txt_score:.2f}, boxes={box_count}, graphic={graphic_score:.2f})"

    elif intent is SemanticIntent.KNOWLEDGE_SPEC:
        has_slide_or_icon_carrier = (layout_txt_score >= 0.15) or (graphic_score >= 0.34)
        thresh = 0.56 if gate_mode is ApprovalGateMode.PURE_BGM_STRICT else 0.44
        if has_slide_or_icon_carrier and total_score >= thresh:
            approved = True
            reason = f"Knowledge spec slide/diagram approved (score={total_score:.2f}, carrier={visual_carrier:.2f})"
        else:
            reason = f"Knowledge chapter shot lacks slide/chart carrier (carrier={visual_carrier:.2f}, score={total_score:.2f})"

    elif intent is SemanticIntent.VISUAL_DEMO:
        if is_chat_dominated_video and plan.visual.slide_text_salience < 0.15:
            if layout_txt_score >= 0.30 and box_count >= 4 and corrob_score >= 0.30:
                approved = True
                reason = f"Verified data card in short approved ({total_score:.2f})"
            else:
                reason = f"Fleeting logo/poster in narrative B-roll suppressed (boxes={box_count}, txt={layout_txt_score:.2f})"
        else:
            thresh = 0.54 if gate_mode is ApprovalGateMode.PURE_BGM_STRICT else 0.42
            if total_score >= thresh and (effective_carrier >= 0.24 or corrob_score >= 0.35):
                approved = True
                reason = f"Visual demo showcase approved (score={total_score:.2f}, carrier={effective_carrier:.2f})"
            else:
                reason = f"Demo candidate below quality threshold (score={total_score:.2f})"

    return CandidateVisualEvidence(
        moment=moment,
        gate_mode=gate_mode,
        graphic_score=graphic_score,
        layout_text_score=layout_txt_score,
        visual_carrier_score=visual_carrier,
        semantic_support_score=sem_support,
        anchor_corroboration_score=corrob_score,
        penalty_score=penalty,
        total_score=total_score,
        provisional_verdict=ScreenshotVerdict.ACCEPTED if approved else ScreenshotVerdict.REJECTED_LOW_EVIDENCE,
        audit_reason=reason,
        ocr_tokens=ocr_tokens,
        ocr_snippet=ocr_snippet,
        ocr_full_text=ocr_full_text,
        matched_anchors=matched_ancs,
        ocr_box_count=box_count,
        gray_small=gray_small,
        edges_small=edges_small,
    )