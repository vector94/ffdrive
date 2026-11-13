"""Stage 3 Pure-CV + Prosodic Candidate Moment Proposer:
1. Sanitized-canvas Dual-Mode Kinematic Scanner:
   - Plateau Detector: captures slide flips, build-animation steps, and live code typing states;
   - Panning Stride Detector: captures conveyor-belt / continuous scrolling catalogs every `stride_fraction` screen;
2. Delayed Audio-Visual OR-Gate Merger (`[-1.0s, +3.0s]` phase-lag alignment):
   - Aligns spoken `DeicticCue`s and `VISUAL_DEMO` chapters with visual plateaus (`HYBRID_ALIGNED`),
     and injects supplementary `SEMANTIC_DEMO_CUE` windows when a `VISUAL_DEMO` chapter has an uncovered live-action tail;
3. Intra-Window Best Single-Frame Selector:
   - Maximizes Laplacian sharpness + local stability + late-plateau completion bias + prosodic pause alignment
     while minimizing MediaPipe human occlusion over the presentation canvas.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import cv2
import numpy as np

from ffdrive.engines.video.shotdecider.lab.contracts.schemas import (
    AudioEvidence,
    CandidateMoment,
    ChapterPlan,
    ExecutionPlan,
    ProposalTriggerKind,
    SemanticIntent,
    SpatialHygieneMask,
    TemporalMotionMode,
)
from ffdrive.engines.video.shotdecider.lab.core.preview_algos import compute_graphic_structure_score

_KERNEL_3X3 = np.ones((3, 3), dtype=np.uint8)


@dataclass(frozen=True, slots=True)
class RawProposalWindow:
    trigger: ProposalTriggerKind
    start_s: float
    end_s: float
    anchor_s: float
    mean_stability: float
    mean_graphic_score: float


@dataclass(frozen=True, slots=True)
class FrameQualityProbe:
    time_s: float
    sharpness_raw: float
    human_occlusion_ratio: float
    stability_score: float


def get_effective_crop_norm(hygiene: SpatialHygieneMask) -> tuple[float, float, float, float]:
    if hygiene.lock_slide_box and hygiene.locked_slide_box_norm is not None:
        return hygiene.locked_slide_box_norm
    return hygiene.active_canvas_norm


def lookup_chapter_at(chapters: Sequence[ChapterPlan], time_s: float) -> ChapterPlan:
    for c in chapters:
        if c.start_s - 1e-3 <= time_s <= c.end_s + 1e-3:
            return c
    if not chapters:
        return ChapterPlan(
            chapter_id=1,
            start_s=0.0,
            end_s=max(1.0, time_s),
            topic="Full Video",
            intent=SemanticIntent.ABSTAIN,
        )
    return chapters[0] if time_s < chapters[0].start_s else chapters[-1]


def compute_sanitized_sharpness(
    bgr_cropped: np.ndarray,
    *,
    crop_norm: tuple[float, float, float, float],
    hygiene: SpatialHygieneMask,
) -> float:
    """Compute resolution-standardized Laplacian variance strictly outside subtitle & watermark masks."""
    h, w = bgr_cropped.shape[:2]
    if h < 16 or w < 16:
        return 0.0

    short = min(h, w)
    if short != 360:
        scale = 360.0 / float(short)
        std_img = cv2.resize(
            bgr_cropped,
            (max(16, int(round(w * scale))), max(16, int(round(h * scale)))),
            interpolation=cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR,
        )
    else:
        std_img = bgr_cropped

    gray = cv2.cvtColor(std_img, cv2.COLOR_BGR2GRAY)
    sh, sw = gray.shape[:2]
    lap = cv2.Laplacian(gray, cv2.CV_32F, ksize=3)

    valid = np.ones((sh, sw), dtype=bool)
    cx0, cy0, cx1, cy1 = crop_norm
    cw = max(1e-4, cx1 - cx0)
    ch = max(1e-4, cy1 - cy0)

    if hygiene.mask_subtitle_band and hygiene.subtitle_band_y_norm is not None:
        sy0, sy1 = hygiene.subtitle_band_y_norm
        ry0 = max(0, int(round(((sy0 - 0.02 - cy0) / ch) * sh)))
        ry1 = min(sh, int(round(((sy1 + 0.02 - cy0) / ch) * sh)))
        if ry1 > ry0 and (sh - (ry1 - ry0)) >= 24:
            valid[ry0:ry1, :] = False

    for wx0, wy0, wx1, wy1 in hygiene.corner_watermarks_norm:
        rx0 = max(0, int(round(((wx0 - cx0) / cw) * sw)))
        ry0 = max(0, int(round(((wy0 - cy0) / ch) * sh)))
        rx1 = min(sw, int(round(((wx1 - cx0) / cw) * sw)))
        ry1 = min(sh, int(round(((wy1 - cy0) / ch) * sh)))
        if rx1 > rx0 and ry1 > ry0:
            valid[ry0:ry1, rx0:rx1] = False

    vals = lap[valid]
    return round(float(vals.var()) if vals.size > 64 else float(lap.var()), 2)


class SanitizedKinematicScanner:
    """Streaming 2.0fps kinematic scanner running strictly inside the Stage 2 sanitized canvas."""

    def __init__(self, plan: ExecutionPlan) -> None:
        self._plan = plan
        self._hyg = plan.visual.hygiene
        self._crop = get_effective_crop_norm(self._hyg)

        self._times: list[float] = []
        self._norm_grays: list[np.ndarray] = []
        self._graphic_scores: list[float] = []
        self._changed_fracs: list[float] = [0.0]
        self._is_cuts: list[bool] = [False]
        self._shifts: list[tuple[float, float, float]] = [(0.0, 0.0, 0.0)]

        self._prev_gray: np.ndarray | None = None
        self._prev_edges: np.ndarray | None = None
        self._prev_f: np.ndarray | None = None
        self._hann = cv2.createHanningWindow((160, 96), cv2.CV_32F)

    def update(self, time_s: float, bgr_small: np.ndarray) -> None:
        fh, fw = bgr_small.shape[:2]
        cx0 = min(fw - 12, max(0, int(round(self._crop[0] * fw))))
        cy0 = min(fh - 12, max(0, int(round(self._crop[1] * fh))))
        cx1 = max(cx0 + 12, min(fw, int(round(self._crop[2] * fw))))
        cy1 = max(cy0 + 12, min(fh, int(round(self._crop[3] * fh))))

        roi = bgr_small[cy0:cy1, cx0:cx1]
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        rh, _ = gray.shape[:2]

        valid_rows = np.ones(rh, dtype=bool)
        if self._hyg.mask_subtitle_band and self._hyg.subtitle_band_y_norm is not None:
            s0 = max(0, int(round((self._hyg.subtitle_band_y_norm[0] - 0.025) * fh)) - cy0)
            s1 = min(rh, int(round((self._hyg.subtitle_band_y_norm[1] + 0.025) * fh)) - cy0)
            if s1 > s0 and (rh - (s1 - s0)) >= 16:
                valid_rows[s0:s1] = False

        clean_gray = cv2.resize(gray[valid_rows, :], (160, 96), interpolation=cv2.INTER_AREA)
        cw_span = max(1e-4, self._crop[2] - self._crop[0])
        ch_span = max(1e-4, self._crop[3] - self._crop[1])
        for wx0, wy0, wx1, wy1 in self._hyg.corner_watermarks_norm:
            rx0 = max(0, int(round(((wx0 - self._crop[0]) / cw_span) * 160)))
            ry0 = max(0, int(round(((wy0 - self._crop[1]) / ch_span) * 96)))
            rx1 = min(160, int(round(((wx1 - self._crop[0]) / cw_span) * 160)))
            ry1 = min(96, int(round(((wy1 - self._crop[1]) / ch_span) * 96)))
            if rx1 > rx0 and ry1 > ry0 and (rx1 - rx0) * (ry1 - ry0) < 160 * 96 * 0.12:
                clean_gray[ry0:ry1, rx0:rx1] = 128

        edges = cv2.Canny(clean_gray, 55, 145) > 0
        clean_f = clean_gray.astype(np.float32)

        if self._prev_gray is not None:
            diff = np.abs(clean_gray.astype(np.int16) - self._prev_gray.astype(np.int16))
            changed = float((diff > 20).mean())

            dil_prev = cv2.dilate(self._prev_edges.astype(np.uint8), _KERNEL_3X3) > 0
            e_sum = int(edges.sum()) + int(self._prev_edges.sum())
            e_recall = float((edges & dil_prev).sum() * 2) / float(e_sum) if e_sum >= 30 else 0.0
            is_cut = changed > 0.24 and e_recall < 0.36

            dx_n, dy_n, resp = 0.0, 0.0, 0.0
            if changed >= 0.008 and not is_cut and self._prev_f is not None:
                (dx, dy), r = cv2.phaseCorrelate(self._prev_f, clean_f, self._hann)
                dx_n, dy_n, resp = dx / 160.0, dy / 96.0, float(r)

            self._changed_fracs.append(round(changed, 5))
            self._is_cuts.append(is_cut)
            self._shifts.append((dx_n, dy_n, resp))

            if changed < 0.009 and self._graphic_scores:
                g_score = self._graphic_scores[-1]
            else:
                g_score = compute_graphic_structure_score(
                    bgr_small,
                    canvas_norm=self._crop,
                    exclude_y_band_norm=self._hyg.subtitle_band_y_norm if self._hyg.mask_subtitle_band else None,
                )
        else:
            g_score = compute_graphic_structure_score(
                bgr_small,
                canvas_norm=self._crop,
                exclude_y_band_norm=self._hyg.subtitle_band_y_norm if self._hyg.mask_subtitle_band else None,
            )

        self._times.append(time_s)
        self._norm_grays.append(clean_gray)
        self._graphic_scores.append(g_score)
        self._prev_gray = clean_gray
        self._prev_edges = edges
        self._prev_f = clean_f

    def extract_visual_windows(self) -> list[RawProposalWindow]:
        n = len(self._times)
        if n < 2:
            return []

        d = self._plan.directives
        min_dwell_s = d.min_plateau_dwell_s
        windows: list[RawProposalWindow] = []

        if d.enable_plateau_detector:
            seg_start: int | None = None
            anchor_gray: np.ndarray | None = None

            def _flush_plateau(i0: int, i1: int) -> None:
                dur = self._times[i1] - self._times[i0]
                if dur + 0.26 < min_dwell_s:
                    return
                mean_g = float(np.mean(self._graphic_scores[i0 : i1 + 1]))
                mean_stab = 1.0 - float(np.mean(self._changed_fracs[i0 : i1 + 1]))
                if d.global_non_speech_mode and mean_g < 0.14 and self._plan.visual.slide_text_salience < 0.10:
                    return
                drift = float((np.abs(self._norm_grays[i1].astype(np.int16) - self._norm_grays[i0].astype(np.int16)) > 22).mean())
                if dur > 26.0 and drift >= 0.022:
                    mid = (i0 + i1) // 2
                    _flush_plateau(i0, mid)
                    _flush_plateau(mid, i1)
                    return

                target_t = self._times[i0] + 0.75 * dur
                windows.append(
                    RawProposalWindow(
                        trigger=ProposalTriggerKind.VISUAL_PLATEAU,
                        start_s=self._times[i0],
                        end_s=self._times[i1],
                        anchor_s=round(target_t, 3),
                        mean_stability=round(float(np.clip(mean_stab, 0.0, 1.0)), 4),
                        mean_graphic_score=round(mean_g, 4),
                    )
                )

            for i in range(1, n):
                step_chg = self._changed_fracs[i]
                is_step_stable = (step_chg < 0.022) and (not self._is_cuts[i])

                if is_step_stable:
                    if seg_start is None:
                        seg_start = i - 1
                        anchor_gray = self._norm_grays[i - 1]
                    else:
                        cum_diff = float(
                            (np.abs(self._norm_grays[i].astype(np.int16) - anchor_gray.astype(np.int16)) > 22).mean()
                        )
                        if cum_diff >= 0.048 and (self._times[i - 1] - self._times[seg_start]) >= min_dwell_s:
                            _flush_plateau(seg_start, i - 1)
                            seg_start = i
                            anchor_gray = self._norm_grays[i]
                else:
                    if seg_start is not None:
                        _flush_plateau(seg_start, i - 1)
                        seg_start = None
                        anchor_gray = None

            if seg_start is not None:
                _flush_plateau(seg_start, n - 1)

        if d.enable_panning_stride_detector:
            cum_dx = 0.0
            cum_dy = 0.0
            pan_start_idx: int | None = None
            stride_thresh = d.panning_stride_fraction

            for i in range(1, n):
                dx_n, dy_n, resp = self._shifts[i]
                step_mag = float(np.hypot(dx_n, dy_n))
                is_pan_step = (
                    resp >= 0.34
                    and 0.010 <= step_mag <= 0.42
                    and not self._is_cuts[i]
                    and self._changed_fracs[i] >= 0.010
                )

                if is_pan_step:
                    if pan_start_idx is None:
                        pan_start_idx = i - 1
                        cum_dx, cum_dy = dx_n, dy_n
                    else:
                        cum_dx += dx_n
                        cum_dy += dy_n

                    net_disp = float(np.hypot(cum_dx, cum_dy))
                    if net_disp >= stride_thresh:
                        t0, t1 = self._times[pan_start_idx], self._times[i]
                        overlaps_plateau = any(
                            min(t1, w.end_s) - max(t0, w.start_s) > 0.5
                            for w in windows
                            if w.trigger is ProposalTriggerKind.VISUAL_PLATEAU
                        )
                        if not overlaps_plateau and (t1 - t0) >= 1.0:
                            mid_i = (pan_start_idx + i) // 2
                            mean_g = float(np.mean(self._graphic_scores[pan_start_idx : i + 1]))
                            windows.append(
                                RawProposalWindow(
                                    trigger=ProposalTriggerKind.PANNING_STRIDE,
                                    start_s=t0,
                                    end_s=t1,
                                    anchor_s=self._times[mid_i],
                                    mean_stability=round(float(np.clip(1.0 - step_mag * 2.0, 0.25, 0.95)), 4),
                                    mean_graphic_score=round(mean_g, 4),
                                )
                            )
                        pan_start_idx = i
                        cum_dx, cum_dy = 0.0, 0.0
                elif self._is_cuts[i] or self._changed_fracs[i] < 0.006:
                    pan_start_idx = None
                    cum_dx, cum_dy = 0.0, 0.0

        self._norm_grays.clear()
        return sorted(windows, key=lambda w: w.start_s)

    def estimate_stability_and_graphic_at(self, t_start: float, t_end: float) -> tuple[float, float]:
        if not self._times:
            return 0.5, 0.0
        t_arr = np.asarray(self._times, dtype=np.float32)
        mask = (t_arr >= t_start - 0.25) & (t_arr <= t_end + 0.25)
        if not mask.any():
            idx = int(np.argmin(np.abs(t_arr - 0.5 * (t_start + t_end))))
            return round(1.0 - self._changed_fracs[idx], 4), round(self._graphic_scores[idx], 4)
        chgs = np.asarray(self._changed_fracs, dtype=np.float32)[mask]
        grs = np.asarray(self._graphic_scores, dtype=np.float32)[mask]
        return round(float(np.clip(1.0 - chgs.mean(), 0.1, 1.0)), 4), round(float(grs.mean()), 4)


def merge_visual_and_semantic_proposals(
    visual_windows: Sequence[RawProposalWindow],
    plan: ExecutionPlan,
    aud: AudioEvidence,
    scanner: SanitizedKinematicScanner,
) -> list[RawProposalWindow]:
    """Delayed OR-Gate Merger (`[-1.0s, +3.0s]` phase-lag window) + Uncovered Demo-Tail Rescue."""
    merged = list(visual_windows)

    allow_chapter_demo_rescue = (
        plan.directives.enable_semantic_demo_rescue
        and not plan.directives.global_non_speech_mode
        and not (
            plan.dominant_intent is SemanticIntent.NARRATIVE_CHAT
            and len(aud.deictic_cues) == 0
            and plan.visual.motion_mode is TemporalMotionMode.CONTINUOUS_ACTION
        )
    )

    for cue in aud.deictic_cues:
        chap = lookup_chapter_at(plan.chapters, cue.time_s)
        if chap.intent is SemanticIntent.SETUP_FILLER:
            continue

        hit_idx = next(
            (
                idx
                for idx, w in enumerate(merged)
                if (w.start_s - 3.0) <= cue.time_s <= (w.end_s + 1.0)
            ),
            None,
        )
        if hit_idx is not None:
            old = merged[hit_idx]
            merged[hit_idx] = RawProposalWindow(
                trigger=ProposalTriggerKind.HYBRID_ALIGNED,
                start_s=old.start_s,
                end_s=old.end_s,
                anchor_s=round(float(np.clip(cue.time_s + 0.8, old.start_s, old.end_s)), 3),
                mean_stability=old.mean_stability,
                mean_graphic_score=old.mean_graphic_score,
            )
        else:
            w0 = max(0.0, round(cue.time_s + 0.3, 3))
            w1 = min(plan.duration_s, round(cue.time_s + 3.2, 3))
            if w1 - w0 >= 0.8:
                stab, g_sc = scanner.estimate_stability_and_graphic_at(w0, w1)
                merged.append(
                    RawProposalWindow(
                        trigger=ProposalTriggerKind.SEMANTIC_DEMO_CUE,
                        start_s=w0,
                        end_s=w1,
                        anchor_s=round(0.5 * (w0 + w1), 3),
                        mean_stability=stab,
                        mean_graphic_score=g_sc,
                    )
                )

    if allow_chapter_demo_rescue:
        is_predominantly_chat = (
            plan.dominant_intent is SemanticIntent.NARRATIVE_CHAT and len(aud.deictic_cues) == 0
        )
        for chap in plan.chapters:
            if chap.intent is not SemanticIntent.VISUAL_DEMO or is_predominantly_chat:
                continue

            overlapping_idxs = [
                idx
                for idx, w in enumerate(merged)
                if min(chap.end_s, w.end_s) - max(chap.start_s, w.start_s) >= 0.6
            ]
            if overlapping_idxs:
                best_i = max(overlapping_idxs, key=lambda idx: merged[idx].mean_stability)
                old = merged[best_i]
                if old.trigger is ProposalTriggerKind.VISUAL_PLATEAU:
                    merged[best_i] = RawProposalWindow(
                        trigger=ProposalTriggerKind.HYBRID_ALIGNED,
                        start_s=old.start_s,
                        end_s=old.end_s,
                        anchor_s=old.anchor_s,
                        mean_stability=old.mean_stability,
                        mean_graphic_score=old.mean_graphic_score,
                    )
                # Uncovered Demo-Tail Rescue: if existing plateaus only touched the early start of the
                # VISUAL_DEMO chapter and >=5.5s of live demo remains uncovered (e.g. #9 running Minecraft!),
                # inject 1 demo window in the middle of that uncovered tail!
                last_cov_end = max(min(chap.end_s, merged[idx].end_s) for idx in overlapping_idxs)
                tail_dur = chap.end_s - last_cov_end
                if tail_dur >= 5.5 and (last_cov_end - chap.start_s) <= 0.35 * (chap.end_s - chap.start_s):
                    center_s = last_cov_end + 0.55 * tail_dur
                    w0 = round(max(last_cov_end + 0.4, center_s - 1.8), 3)
                    w1 = round(min(chap.end_s, center_s + 1.8), 3)
                    stab, g_sc = scanner.estimate_stability_and_graphic_at(w0, w1)
                    merged.append(
                        RawProposalWindow(
                            trigger=ProposalTriggerKind.SEMANTIC_DEMO_CUE,
                            start_s=w0,
                            end_s=w1,
                            anchor_s=round(center_s, 3),
                            mean_stability=stab,
                            mean_graphic_score=g_sc,
                        )
                    )
            else:
                c_dur = chap.end_s - chap.start_s
                if c_dur < 1.0:
                    continue
                n_probes = 1 if c_dur <= 28.0 else 2
                for k in range(n_probes):
                    center_s = chap.start_s + c_dur * ((k + 1) / float(n_probes + 1))
                    w0 = max(chap.start_s, round(center_s - 1.8, 3))
                    w1 = min(chap.end_s, round(center_s + 1.8, 3))
                    stab, g_sc = scanner.estimate_stability_and_graphic_at(w0, w1)
                    merged.append(
                        RawProposalWindow(
                            trigger=ProposalTriggerKind.SEMANTIC_DEMO_CUE,
                            start_s=w0,
                            end_s=w1,
                            anchor_s=round(center_s, 3),
                            mean_stability=stab,
                            mean_graphic_score=g_sc,
                        )
                    )

    merged.sort(key=lambda w: (w.start_s, w.end_s))
    return merged


def plan_intra_window_sample_times(
    window: RawProposalWindow,
    prosodic_pauses_s: Sequence[float],
    *,
    max_probes_per_window: int = 4,
) -> list[float]:
    dur = max(0.0, window.end_s - window.start_s)
    if dur <= 0.6:
        return [round(0.5 * (window.start_s + window.end_s), 3)]

    if window.trigger in (ProposalTriggerKind.VISUAL_PLATEAU, ProposalTriggerKind.HYBRID_ALIGNED):
        fracs = (0.45, 0.72, 0.88) if dur >= 2.2 else (0.50, 0.80)
    else:
        fracs = (0.30, 0.55, 0.80) if dur >= 2.0 else (0.50,)

    candidates = [round(window.start_s + f * dur, 3) for f in fracs]
    if window.start_s <= window.anchor_s <= window.end_s:
        candidates.append(round(window.anchor_s, 3))

    lo_pause = window.start_s + 0.30 * dur
    hi_pause = max(lo_pause, window.end_s - 0.15)
    in_win_pauses = [p for p in prosodic_pauses_s if lo_pause <= p <= hi_pause]
    if in_win_pauses:
        candidates.append(round(in_win_pauses[-1], 3))

    deduped: list[float] = []
    for ts in sorted(set(candidates), reverse=True):
        if all(abs(ts - ex) >= 0.35 for ex in deduped):
            deduped.append(ts)
        if len(deduped) >= max_probes_per_window:
            break

    return sorted(deduped)


def select_best_frame_in_window(
    window: RawProposalWindow,
    probes: Sequence[FrameQualityProbe],
    prosodic_pauses_s: Sequence[float],
    chapters: Sequence[ChapterPlan],
    candidate_id: int,
) -> CandidateMoment:
    if not probes:
        chap = lookup_chapter_at(chapters, window.anchor_s)
        return CandidateMoment(
            candidate_id=candidate_id,
            trigger=window.trigger,
            window_start_s=round(window.start_s, 3),
            window_end_s=round(window.end_s, 3),
            best_frame_s=round(window.anchor_s, 3),
            sharpness_score=0.0,
            human_occlusion_ratio=0.0,
            stability_score=window.mean_stability,
            chapter_id=chap.chapter_id,
            chapter_intent=chap.intent,
        )

    max_sharp = max(max(p.sharpness_raw for p in probes), 1.0)
    dur = max(0.1, window.end_s - window.start_s)

    best_probe = probes[0]
    best_utility = -1e9

    for p in probes:
        rel_sharp = p.sharpness_raw / max_sharp
        abs_sharp = min(1.0, p.sharpness_raw / 260.0)
        sharp_term = 0.65 * rel_sharp + 0.35 * abs_sharp
        occlusion_cleanliness = max(0.0, 1.0 - 1.35 * p.human_occlusion_ratio)

        progress = float(np.clip((p.time_s - window.start_s) / dur, 0.0, 1.0))
        completion_bonus = (
            min(1.0, progress / 0.82)
            if window.trigger in (ProposalTriggerKind.VISUAL_PLATEAU, ProposalTriggerKind.HYBRID_ALIGNED)
            else 0.75
        )
        near_pause = any(abs(p.time_s - pz) <= 0.45 for pz in prosodic_pauses_s)
        pause_bonus = 1.0 if near_pause else 0.0

        utility = (
            0.38 * sharp_term
            + 0.32 * occlusion_cleanliness
            + 0.20 * p.stability_score
            + 0.06 * completion_bonus
            + 0.04 * pause_bonus
        )
        if utility > best_utility:
            best_utility = utility
            best_probe = p

    chap = lookup_chapter_at(chapters, best_probe.time_s)
    norm_sharp_01 = round(float(np.clip(best_probe.sharpness_raw / 320.0, 0.0, 1.0)), 4)

    return CandidateMoment(
        candidate_id=candidate_id,
        trigger=window.trigger,
        window_start_s=round(window.start_s, 3),
        window_end_s=round(window.end_s, 3),
        best_frame_s=round(best_probe.time_s, 3),
        sharpness_score=norm_sharp_01,
        human_occlusion_ratio=round(best_probe.human_occlusion_ratio, 4),
        stability_score=round(best_probe.stability_score, 4),
        chapter_id=chap.chapter_id,
        chapter_intent=chap.intent,
    )