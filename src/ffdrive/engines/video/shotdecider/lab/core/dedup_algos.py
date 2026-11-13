"""Stage 4 Backward Subsumption & Cross-View Deduplication Engine (tracks `subsumed_candidate_ids`)."""

from __future__ import annotations

from collections.abc import Sequence

import cv2
import numpy as np

from ffdrive.engines.video.shotdecider.lab.contracts.schemas import (
    EvaluatedCandidate,
    ExecutionPlan,
    ScreenshotVerdict,
    TemporalMotionMode,
)
from ffdrive.engines.video.shotdecider.lab.core.judge_algos import CandidateVisualEvidence

_KERNEL_3X3 = np.ones((3, 3), dtype=np.uint8)


def _compute_edge_retention(
    ev_a: CandidateVisualEvidence,
    ev_b: CandidateVisualEvidence,
) -> tuple[float, float, float]:
    ea = ev_a.edges_small
    eb = ev_b.edges_small
    cnt_a = int(ea.sum())
    cnt_b = int(eb.sum())
    if cnt_a < 20 or cnt_b < 20:
        return 0.0, 0.0, 1.0

    eb_dil = cv2.dilate(eb.astype(np.uint8), _KERNEL_3X3) > 0
    ea_dil = cv2.dilate(ea.astype(np.uint8), _KERNEL_3X3) > 0
    ret_ab = float((ea & eb_dil).sum()) / float(cnt_a)
    ret_ba = float((eb & ea_dil).sum()) / float(cnt_b)
    return ret_ab, ret_ba, float(cnt_b) / float(cnt_a)


def _token_containment(smaller: frozenset[str], larger: frozenset[str]) -> float:
    if not smaller:
        return 1.0
    return len(smaller & larger) / float(len(smaller))


def _is_incremental_subsumed(
    earlier: CandidateVisualEvidence,
    later: CandidateVisualEvidence,
    *,
    max_horizon_s: float = 95.0,
) -> bool:
    dt = later.moment.best_frame_s - earlier.moment.best_frame_s
    if dt <= 0.0 or dt > max_horizon_s:
        return False

    mean_luma_diff = abs(float(earlier.gray_small.mean()) - float(later.gray_small.mean()))
    if mean_luma_diff > 42.0:
        return False

    ret_ab, ret_ba, edge_growth = _compute_edge_retention(earlier, later)

    if ret_ab >= 0.85 and ret_ba >= 0.85 and 0.85 <= edge_growth <= 1.18:
        tok_sim = _token_containment(earlier.ocr_tokens, later.ocr_tokens)
        if tok_sim >= 0.80:
            return True

    tok_a = earlier.ocr_tokens
    tok_b = later.ocr_tokens
    containment = _token_containment(tok_a, tok_b)

    if len(tok_a) >= 2:
        if (
            ret_ab >= 0.70
            and edge_growth >= 0.94
            and len(tok_b) >= len(tok_a)
            and containment >= 0.74
        ):
            return True
    else:
        if ret_ab >= 0.78 and edge_growth >= 0.98 and mean_luma_diff <= 22.0:
            return True

    return False


def _orb_spatially_spread_duplicate(
    gray_a: np.ndarray,
    gray_b: np.ndarray,
    orb: cv2.ORB,
    bf: cv2.BFMatcher,
) -> bool:
    kp_a, des_a = orb.detectAndCompute(gray_a, None)
    kp_b, des_b = orb.detectAndCompute(gray_b, None)
    if des_a is None or des_b is None or len(des_a) < 14 or len(des_b) < 14:
        return False

    matches = bf.knnMatch(des_a, des_b, k=2)
    good = [m for pair in matches if len(pair) == 2 for m, n in [pair] if m.distance < 0.75 * n.distance]
    if len(good) < 14:
        return False

    pts_a = np.float32([kp_a[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    pts_b = np.float32([kp_b[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    _, mask = cv2.findHomography(pts_a, pts_b, cv2.RANSAC, 5.0)
    if mask is None:
        return False

    inliers_a = pts_a[mask.ravel() == 1].reshape(-1, 2)
    if len(inliers_a) < 16:
        return False

    h, w = gray_a.shape[:2]
    x_span = (float(inliers_a[:, 0].max()) - float(inliers_a[:, 0].min())) / float(w)
    y_span = (float(inliers_a[:, 1].max()) - float(inliers_a[:, 1].min())) / float(h)
    area_frac = x_span * y_span

    return y_span >= 0.18 and area_frac >= 0.11


def finalize_subsumption_and_dedup(
    evidences: Sequence[CandidateVisualEvidence],
    plan: ExecutionPlan,
) -> list[EvaluatedCandidate]:
    n = len(evidences)
    if n == 0:
        return []

    verdicts: list[ScreenshotVerdict] = [ev.provisional_verdict for ev in evidences]
    subsumed_by: list[int | None] = [None] * n
    reasons: list[str] = [ev.audit_reason for ev in evidences]
    novel_ratios: list[float] = [1.0] * n

    is_panning_video = plan.visual.motion_mode is TemporalMotionMode.COHERENT_PANNING

    # Pass 1: Backward Subsumption
    if not is_panning_video:
        accepted_idxs = [i for i in range(n) if verdicts[i] is ScreenshotVerdict.ACCEPTED]
        direct_parent: dict[int, int] = {}

        for pos, i in enumerate(accepted_idxs):
            ev_i = evidences[i]
            best_later_idx: int | None = None
            for j in accepted_idxs[pos + 1 :]:
                ev_j = evidences[j]
                if ev_j.moment.best_frame_s - ev_i.moment.best_frame_s > 95.0:
                    break
                if _is_incremental_subsumed(ev_i, ev_j):
                    best_later_idx = j

            if best_later_idx is not None:
                direct_parent[i] = best_later_idx

        for i in list(direct_parent.keys()):
            target = direct_parent[i]
            visited = {i}
            while target in direct_parent and target not in visited:
                visited.add(target)
                target = direct_parent[target]
            verdicts[i] = ScreenshotVerdict.SUBSUMED_BY_LATER
            subsumed_by[i] = evidences[target].moment.candidate_id
            reasons[i] = (
                f"Incremental build/repeat subsumed by completed state #{evidences[target].moment.candidate_id} "
                f"@ {evidences[target].moment.best_frame_s:.1f}s"
            )

    # Pass 2: Forward Cross-View Dedup & Panning Novelty Gating
    orb = cv2.ORB_create(nfeatures=280)
    bf = cv2.BFMatcher(cv2.NORM_HAMMING)

    kept_history: list[CandidateVisualEvidence] = []
    recent_panning_tokens: list[frozenset[str]] = []

    for i, ev in enumerate(evidences):
        if verdicts[i] is not ScreenshotVerdict.ACCEPTED:
            continue

        if is_panning_video:
            ref_union: set[str] = set()
            for r_toks in recent_panning_tokens[-4:]:
                ref_union.update(r_toks)
        else:
            ref_union = set()
            for prev_ev in kept_history:
                ref_union.update(prev_ev.ocr_tokens)

        if ev.ocr_tokens:
            new_toks = ev.ocr_tokens - ref_union
            novel_r = round(len(new_toks) / float(len(ev.ocr_tokens)), 4)
        else:
            novel_r = 1.0 if not kept_history else 0.5
        novel_ratios[i] = novel_r

        if is_panning_video and kept_history:
            last_kept = kept_history[-1]
            dt_last = ev.moment.best_frame_s - last_kept.moment.best_frame_s
            if dt_last < 7.5 and novel_r < 0.75:
                verdicts[i] = ScreenshotVerdict.DEDUP_CROSS_VIEW
                subsumed_by[i] = last_kept.moment.candidate_id
                reasons[i] = f"Panning overlap spaced {dt_last:.1f}s after #{last_kept.moment.candidate_id} (novelty={novel_r:.0%})"
                continue
            if ev.ocr_tokens and novel_r < 0.48:
                verdicts[i] = ScreenshotVerdict.DEDUP_CROSS_VIEW
                subsumed_by[i] = last_kept.moment.candidate_id
                reasons[i] = f"Panning card tokens already captured in recent plate (novelty={novel_r:.0%})"
                continue

        matched_dup_id: int | None = None
        for prev_ev in reversed(kept_history):
            ret_ab, ret_ba, _ = _compute_edge_retention(ev, prev_ev)
            if ret_ab >= 0.82 and ret_ba >= 0.82:
                matched_dup_id = prev_ev.moment.candidate_id
                break

            if len(ev.ocr_tokens) >= 3 and len(prev_ev.ocr_tokens) >= 3:
                overlap = len(ev.ocr_tokens & prev_ev.ocr_tokens) / float(len(ev.ocr_tokens))
                if overlap >= 0.82 and novel_r < 0.25:
                    matched_dup_id = prev_ev.moment.candidate_id
                    break

            if novel_r < 0.32 and _orb_spatially_spread_duplicate(ev.gray_small, prev_ev.gray_small, orb, bf):
                matched_dup_id = prev_ev.moment.candidate_id
                break

        if matched_dup_id is not None:
            verdicts[i] = ScreenshotVerdict.DEDUP_CROSS_VIEW
            subsumed_by[i] = matched_dup_id
            reasons[i] = f"Duplicate/cut-back of earlier accepted shot #{matched_dup_id}"
            continue

        kept_history.append(ev)
        if ev.ocr_tokens:
            recent_panning_tokens.append(ev.ocr_tokens)

    # Collect inverse map: accepted_candidate_id -> sorted tuple of subsumed earlier candidate_ids
    children_by_parent: dict[int, list[int]] = {}
    for j in range(n):
        if verdicts[j] is ScreenshotVerdict.SUBSUMED_BY_LATER and subsumed_by[j] is not None:
            parent_cid = subsumed_by[j]
            children_by_parent.setdefault(parent_cid, []).append(evidences[j].moment.candidate_id)

    results: list[EvaluatedCandidate] = []
    for i, ev in enumerate(evidences):
        cid = ev.moment.candidate_id
        sub_kids = tuple(sorted(children_by_parent.get(cid, ()))) if verdicts[i] is ScreenshotVerdict.ACCEPTED else ()
        results.append(
            EvaluatedCandidate(
                candidate_id=cid,
                time_s=ev.moment.best_frame_s,
                gate_mode=ev.gate_mode,
                verdict=verdicts[i],
                total_score=ev.total_score,
                visual_carrier_score=ev.visual_carrier_score,
                semantic_support_score=ev.semantic_support_score,
                anchor_corroboration_score=ev.anchor_corroboration_score,
                novel_token_ratio=novel_ratios[i],
                penalty_score=ev.penalty_score,
                matched_anchors=ev.matched_anchors,
                ocr_snippet=ev.ocr_snippet,
                subsumed_by_id=subsumed_by[i],
                saved_image_path=None,
                audit_reason=reasons[i],
                ocr_full_text=ev.ocr_full_text,
                subsumed_candidate_ids=sub_kids,
            )
        )

    return results