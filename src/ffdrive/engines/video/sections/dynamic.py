"""Dynamic-section classification: slides accompanied by localized motion, live camera speakers, and screen demos."""

from __future__ import annotations

import cv2
import numpy as np

from ffdrive.core.words import words_of
from ffdrive.engines.ocr.interface import OcrEngine
from ffdrive.engines.video.sections.area import (
    compute_ssim,
    is_blank,
    locate_section_area,
    prepare_slide_crop,
    remove_black_borders,
    remove_black_borders_with_box,
)
from ffdrive.engines.video.sections.detectors import (
    batch_polarity_read,
    dedup_ocr_lines,
    detect_faces_yunet,
    mouth_roi_motion,
)
from ffdrive.engines.video.sections.session import VideoSession
from ffdrive.engines.video.sections.stretches import (
    FrameStash,
    SpanCandidate,
    extract_settled_stretches,
    is_continuous_interaction_gap,
    make_candidate,
    recover_gap_subholds,
    select_sharpest_timestamp,
)
from ffdrive.engines.video.sections.timeline import TimelineTensors


def _is_pan_or_scroll(tt: TimelineTensors, f0: int, f1: int) -> bool:
    """Whether `[f0, f1)` exhibits sustained, coherent 2D translational panning or scrolling."""
    hi = min(len(tt.phase_dx), f1)
    if hi - f0 < max(4, int(round(5.0 * tt.fps))):
        return False
    dx = tt.phase_dx[f0:hi]
    dy = tt.phase_dy[f0:hi]
    conf = tt.phase_conf[f0:hi]
    mag = np.hypot(dx, dy)
    lo_mag = 0.024 * tt.step_s
    hi_mag = min(0.45, 0.70 * tt.step_s)
    valid = (conf >= 0.35) & (mag >= lo_mag) & (mag <= hi_mag)
    if int(valid.sum()) < max(3, int(round(2.5 * tt.fps)), int(0.22 * (hi - f0))):
        return False
    net_disp = float(np.hypot(float(dx[valid].sum()), float(dy[valid].sum())))
    tot_path = float(mag[valid].sum())
    return net_disp >= 0.65 and (net_disp / max(1e-6, tot_path)) >= 0.45


def _extract_pan_scroll_keyframes(
    session: VideoSession,
    tt: TimelineTensors,
    stash: FrameStash,
    ocr: OcrEngine,
    f0: int,
    f1: int,
    start_s: float,
    end_s: float,
    min_stretch_s: float,
) -> list[SpanCandidate]:
    """Emit one full-frame picture each time translational pan/scroll shifts by ~half a viewport (`overlap <= 0.42`)."""
    orig_w, orig_h = session.width, session.height
    cbox = (0, 0, orig_w, orig_h)
    hi = min(len(tt.phase_dx), f1)
    min_span_s = max(3.5, float(min_stretch_s))
    step_s = tt.step_s
    max_step_disp = min(0.45, 0.70 * step_s)

    def _pan_windows(sub_s0: float, sub_s1: float) -> list[tuple[float, float, float]]:
        sub_f0 = max(f0, min(hi, int(round(sub_s0 / step_s))))
        sub_f1 = max(sub_f0, min(hi, int(round(sub_s1 / step_s))))
        out_w: list[tuple[float, float, float]] = []
        cur_s = sub_s0
        acc_x = 0.0
        acc_y = 0.0
        for idx in range(sub_f0, sub_f1):
            if tt.phase_conf[idx] >= 0.30:
                dx_i = float(tt.phase_dx[idx])
                dy_i = float(tt.phase_dy[idx])
                if abs(dx_i) <= max_step_disp and abs(dy_i) <= max_step_disp:
                    acc_x += dx_i
                    acc_y += dy_i
            t_here = min(sub_s1, (idx + 1) * step_s)
            overlap = max(0.0, 1.0 - abs(acc_x)) * max(0.0, 1.0 - abs(acc_y))
            if overlap <= 0.42 and (t_here - cur_s) >= min_span_s:
                out_w.append((cur_s, t_here, t_here))
                cur_s = t_here
                acc_x = 0.0
                acc_y = 0.0
        if sub_s1 - cur_s >= 1.5 or not out_w:
            out_w.append((cur_s, sub_s1, sub_s1))
        elif out_w:
            out_w[-1] = (out_w[-1][0], sub_s1, sub_s1)
        return out_w

    holds = recover_gap_subholds(session, tt, start_s, end_s, tt.caption_band_mask, min_span_s)
    raw_spans: list[tuple[float, float, float]] = []
    if holds:
        cur_p = start_s
        for hs, he, hseen in holds:
            if hs - cur_p >= 2.0:
                raw_spans.extend(_pan_windows(cur_p, hs))
            raw_spans.append((hs, he, hseen))
            cur_p = he
        if end_s - cur_p >= 2.0:
            raw_spans.extend(_pan_windows(cur_p, end_s))
    else:
        raw_spans = _pan_windows(start_s, end_s)

    spans_out: list[SpanCandidate] = []
    for b0 in range(0, len(raw_spans), 16):
        batch = raw_spans[b0 : b0 + 16]
        crops: list[np.ndarray] = []
        valid_meta: list[tuple[float, float, np.ndarray]] = []
        for s0, s1, seen_t in batch:
            cap_t = select_sharpest_timestamp(tt, s0, seen_t, s1)
            fr = session.frame_at(cap_t)
            if fr is None:
                continue
            clean = remove_black_borders(fr)
            if is_blank(clean):
                continue
            crops.append(clean)
            valid_meta.append((s0, s1, clean))
        for (s0, s1, clean), txt in zip(valid_meta, batch_polarity_read(ocr, crops)):
            spans_out.append(make_candidate(stash, "slide", s0, s1, cbox, clean, txt))
    return spans_out


def _is_closeup_face(fw: int, fh: int, score: float, frame_w: int, frame_h: int) -> bool:
    """Whether a detected face is a zoomed camera close-up rather than a full-body presenter or corner PiP."""
    if score < 0.58:
        return False
    f_area = (fw * fh) / max(1.0, float(frame_w * frame_h))
    fh_rel = fh / max(1.0, float(frame_h))
    return f_area >= 0.095 or fh_rel >= 0.45


def is_live_closeup_frame(tt: TimelineTensors, cap_t: float) -> bool:
    """Whether the uncropped timeline frame around `cap_t` shows a live zoomed speaker close-up (not a still photo)."""
    n_tf = len(tt.frames)
    if n_tf < 2:
        return False
    fi = max(0, min(n_tf - 1, int(round(cap_t * tt.fps))))
    d_fi = max(1, int(round(1.0 * tt.fps)))
    faces = detect_faces_yunet(tt.bgr_frame(fi))
    for (fx, fy, fw, fh), _, sc in faces:
        if not _is_closeup_face(fw, fh, sc, tt.tw, tt.th):
            continue
        other_i = max(0, fi - d_fi) if fi >= d_fi else min(n_tf - 1, fi + d_fi)
        if other_i == fi:
            return True
        x0, y0 = max(0, fx), max(0, fy)
        x1, y1 = min(tt.tw, fx + fw), min(tt.th, fy + fh)
        if x1 - x0 >= 16 and y1 - y0 >= 16:
            if compute_ssim(tt.frames[fi][y0:y1, x0:x1], tt.frames[other_i][y0:y1, x0:x1], width=128) < 0.985:
                return True
    return False


def _partition_composite_subintervals(
    tt: TimelineTensors, f0: int, f1: int, min_stretch_s: float
) -> list[tuple[int, int]] | None:
    """Split a dynamic run only when sustained (>= 10s) full-frame motion alternates with composite slide+motion."""
    n_len = f1 - f0
    if n_len < max(16, int(round(20.0 * tt.fps))):
        return None
    step_b = max(2, int(round(2.0 * tt.fps)))  # ~2.0s blocks
    blocks = list(range(f0, f1, step_b))
    if len(blocks) < 8:
        return None

    cell_scale = (tt.tw * tt.th) / (640.0 * 360.0)
    min_comp_cells = max(4, int(round(10 * cell_scale)))
    k3 = np.ones((3, 3), np.uint8)
    is_comp: list[bool] = []
    for b_idx in blocks:
        w0, w1 = max(f0, b_idx - step_b), min(f1, b_idx + step_b)
        loc_mov = cv2.dilate((tt.motion_mask[w0:w1].mean(axis=0) >= 0.30).astype(np.uint8), k3) > 0
        loc_stat = ~(loc_mov | tt.caption_band_mask)
        if float(loc_stat.mean()) < 0.40:
            is_comp.append(False)
            continue
        mid_i = min(len(tt.blk_ptp) - 1, b_idx + min(step_b // 2, (f1 - b_idx) // 2))
        s_flat_b = float((tt.blk_ptp[mid_i][loc_stat] <= 6).mean())
        ptp_gate = 26 if s_flat_b >= 0.72 else 45
        is_comp.append(int((tt.blk_ptp[mid_i][loc_stat] >= ptp_gate).sum()) >= min_comp_cells)

    # Smooth isolated 1-2 block (<= 4.0s) blips
    smoothed = list(is_comp)
    for k in range(1, len(smoothed) - 1):
        if smoothed[k - 1] == smoothed[k + 1] and smoothed[k] != smoothed[k - 1]:
            smoothed[k] = smoothed[k - 1]

    if all(smoothed) or not any(smoothed):
        return None

    runs: list[tuple[int, int, bool]] = []
    r_start = 0
    for k in range(1, len(smoothed)):
        if smoothed[k] != smoothed[r_start]:
            runs.append((blocks[r_start], blocks[k], smoothed[r_start]))
            r_start = k
    runs.append((blocks[r_start], f1, smoothed[r_start]))

    min_frames = max(int(round(10.0 * tt.fps)), int(round(min_stretch_s / tt.step_s)))
    if not (any(flag and (b - a) >= min_frames for a, b, flag in runs)
            and any((not flag) and (b - a) >= min_frames for a, b, flag in runs)):
        return None

    # Merge tiny sub-runs (< min_frames) into their preceding or following neighbor
    merged: list[tuple[int, int]] = []
    for a, b, _ in runs:
        if merged and (b - a) < min_frames:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    if len(merged) >= 2 and (merged[0][1] - merged[0][0]) < min_frames:
        merged[1] = (merged[0][0], merged[1][1])
        merged.pop(0)
    return merged if len(merged) >= 2 else None


def sample_motion_demo_keyframes(session: VideoSession, start_s: float, end_s: float,
                                 crop_box: tuple[int, int, int, int], ocr: OcrEngine,
                                 max_keyframes: int = 6) -> tuple[np.ndarray | None, str]:
    """Sample visually distinct keyframes across a motion demo span and read their unique text lines."""
    dur = max(0.5, end_s - start_s)
    n_k = min(max_keyframes, max(2, int(round(dur / 3.5)) + 1))
    ts_list = [start_s + dur * (i + 0.5) / n_k for i in range(n_k)]
    x0, y0, x1, y1 = crop_box
    crops: list[np.ndarray] = []
    mid_bgr: np.ndarray | None = None
    for idx, ts in enumerate(ts_list):
        fr = session.frame_at(ts)
        if fr is None:
            continue
        c = remove_black_borders(fr[y0:y1, x0:x1].copy())
        if idx == len(ts_list) // 2 or mid_bgr is None:
            mid_bgr = c
        if crops and compute_ssim(crops[-1], c, width=240) >= 0.96:
            continue
        crops.append(c)

    return mid_bgr, dedup_ocr_lines(batch_polarity_read(ocr, crops))


def is_live_speaker_shot(session: VideoSession, clean_img: np.ndarray, txt: str, start_s: float, end_s: float,
                         crop_box: tuple[int, int, int, int]) -> bool:
    """Whether a low-word span is a live speaker camera shot rather than a slide holding a still portrait photo."""
    yfaces = [f for f in detect_faces_yunet(clean_img) if f[2] >= 0.65]
    face_share = sum(fw * fh for (_, _, fw, fh), _, _ in yfaces) / max(1, clean_img.shape[0] * clean_img.shape[1])
    if len(yfaces) < 2 and face_share < 0.035:
        return False
    t_a = start_s + 0.25 * (end_s - start_s)
    t_b = start_s + 0.75 * (end_s - start_s)
    fa, fb = session.frame_at(t_a), session.frame_at(t_b)
    if fa is not None and fb is not None:
        x0, y0, x1, y1 = crop_box
        ca, cb = fa[y0:y1, x0:x1], fb[y0:y1, x0:x1]
        if compute_ssim(ca, cb, width=240) < 0.985:
            return True
        _, (rx0, ry0, rx1, ry1) = remove_black_borders_with_box(ca)
        ca_m, cb_m = ca[ry0:ry1, rx0:rx1], cb[ry0:ry1, rx0:rx1]
        if any(mouth_roi_motion([ca_m, cb_m], lms) >= 1.8 for _, lms, _ in yfaces):
            return True
    return face_share >= 0.06 and len(words_of(txt)) <= 2


def emit_demo_or_speaker(session: VideoSession, stash: FrameStash, start_s: float, end_s: float,
                         cbox: tuple[int, int, int, int], ocr: OcrEngine) -> SpanCandidate:
    mid_b, demo_txt = sample_motion_demo_keyframes(session, start_s, end_s, cbox, ocr)
    if mid_b is not None and len(words_of(demo_txt)) <= 4 and is_live_speaker_shot(
        session, mid_b, demo_txt, start_s, end_s, cbox
    ):
        return make_candidate(stash, "camera_people", start_s, end_s, cbox, mid_b, "")
    return make_candidate(stash, "motion_demo", start_s, end_s, cbox, mid_b, demo_txt)


def analyze_dynamic_segment(session: VideoSession, tt: TimelineTensors, stash: FrameStash, ocr: OcrEngine,
                            f0: int, f1: int, start_s: float, end_s: float,
                            min_stretch_s: float, min_subhold_s: float = 2.0) -> list[SpanCandidate]:
    """Separate pans/scrolls, composite presenter-over-slide runs, UI demos, and verified live camera shots."""
    if _is_pan_or_scroll(tt, f0, f1):
        return _extract_pan_scroll_keyframes(session, tt, stash, ocr, f0, f1, start_s, end_s, min_stretch_s)

    sub_runs = _partition_composite_subintervals(tt, f0, f1, min_stretch_s)
    if sub_runs is not None:
        out_all: list[SpanCandidate] = []
        for idx_r, (sf0, sf1) in enumerate(sub_runs):
            s_lo = start_s if idx_r == 0 else max(start_s, sf0 * tt.step_s)
            s_hi = end_s if idx_r == len(sub_runs) - 1 else min(end_s, sf1 * tt.step_s)
            if s_hi - s_lo < 0.8:
                continue
            if _is_pan_or_scroll(tt, sf0, sf1):
                out_all.extend(_extract_pan_scroll_keyframes(session, tt, stash, ocr, sf0, sf1, s_lo, s_hi, min_stretch_s))
            else:
                out_all.extend(
                    _analyze_dynamic_unit(session, tt, stash, ocr, sf0, sf1, s_lo, s_hi, min_stretch_s, min_subhold_s)
                )
        return out_all

    return _analyze_dynamic_unit(session, tt, stash, ocr, f0, f1, start_s, end_s, min_stretch_s, min_subhold_s)


def _analyze_dynamic_unit(session: VideoSession, tt: TimelineTensors, stash: FrameStash, ocr: OcrEngine,
                          f0: int, f1: int, start_s: float, end_s: float,
                          min_stretch_s: float, min_subhold_s: float = 2.0) -> list[SpanCandidate]:
    """Classify one coherent dynamic interval into composite slide+motion, UI demo, or face-verified camera shot."""
    orig_w, orig_h = session.width, session.height
    gh, gw = tt.motion_mask.shape[1], tt.motion_mask.shape[2]
    cell_scale = (tt.tw * tt.th) / (640.0 * 360.0)
    dyn_freq = tt.motion_mask[f0:f1].mean(axis=0)
    ov_any_seg = tt.overlay_mask[f0:f1].any(axis=0) | tt.caption_band_mask
    mean_scc = float(tt.scc_score[f0:f1].mean())
    mean_hpp = float(tt.hpp_comb[f0:f1].mean())
    mean_sharp = float(tt.sharp_share[f0:f1].mean())

    moving_mask = (dyn_freq >= 0.30).astype(np.uint8)
    n_lbl, _, stats, _ = cv2.connectedComponentsWithStats(moving_mask, connectivity=8)
    sig_boxes: list[tuple[int, int, int, int]] = []
    for lbl in range(1, n_lbl):
        x, y, cw, ch, area = stats[lbl]
        share = area / max(1, gh * gw)
        if share < 0.004:
            continue
        touches_small_corner = (x <= 2 or (x + cw) >= gw - 2) and (y <= 2 or (y + ch) >= gh - 2) and share <= 0.05
        if not touches_small_corner:
            sig_boxes.append((x, y, cw, ch))

    non_stat = (dyn_freq >= 0.25) | ov_any_seg
    non_stat_dil = cv2.dilate(non_stat.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    stat_cells = ~non_stat_dil
    stat_share = float(stat_cells.mean())

    stat_scc = 0.0
    stat_sharp_cells = 0
    stat_drawn_cells = 0
    is_flat_diagram_canvas = False
    if stat_share >= 0.36:
        stat_ptp = tt.blk_ptp[f0:f1][:, stat_cells]
        s_flat = float((stat_ptp <= 6).mean())
        med_ptp = np.median(tt.blk_ptp[f0:f1], axis=0)
        if s_flat >= 0.72:
            is_flat_diagram_canvas = True
            s_sharp = float((stat_ptp >= 32).mean())
            stat_scc = float(np.clip(s_flat + 2.0 * s_sharp, 0.0, 1.0))
            stat_sharp_cells = int((med_ptp[stat_cells] >= 28).sum())
            stat_drawn_cells = int((med_ptp[stat_cells] > 14).sum())
        else:
            s_sharp = float((stat_ptp >= 75).mean())
            s_mid = float(((stat_ptp >= 12) & (stat_ptp <= 55)).mean())
            stat_scc = float(np.clip(s_flat + 2.0 * s_sharp - 1.2 * s_mid, 0.0, 1.0))
            stat_sharp_cells = int((med_ptp[stat_cells] >= 50).sum())
            stat_drawn_cells = int((med_ptp[stat_cells] > 18).sum())

    localized_motion = False
    union_box: tuple[int, int, int, int] | None = None
    if sig_boxes:
        ux0, uy0 = min(b[0] for b in sig_boxes), min(b[1] for b in sig_boxes)
        ux1, uy1 = max(b[0] + b[2] for b in sig_boxes), max(b[1] + b[3] for b in sig_boxes)
        uw, uh = ux1 - ux0, uy1 - uy0
        union_box = (ux0, uy0, uw, uh)
        localized_motion = (uw / gw <= 0.58) or ((uw * uh) / max(1, gh * gw) <= 0.58 and uh / gh <= 0.75)

    mid_frame = session.frame_at((start_s + end_s) * 0.5)
    is_centered_anchor = False
    if localized_motion:
        probe_indices = sorted({max(f0, min(f1 - 1, f0 + int((f1 - f0) * q))) for q in (0.25, 0.50, 0.75)})
        closeup_probes = 0
        for p_idx in probe_indices:
            p_faces = detect_faces_yunet(tt.bgr_frame(p_idx))
            if any(_is_closeup_face(fw, fh, sc, tt.tw, tt.th) for (_, _, fw, fh), _, sc in p_faces):
                closeup_probes += 1
        if closeup_probes >= max(1, (len(probe_indices) + 1) // 2):
            is_centered_anchor = True
        elif mid_frame is not None:
            for (fx, _, fw, fh), _, fscore in detect_faces_yunet(mid_frame):
                f_area = (fw * fh) / max(1.0, float(orig_w * orig_h))
                f_cx = fx + fw * 0.5
                if _is_closeup_face(fw, fh, fscore, orig_w, orig_h) or (
                    fscore >= 0.75
                    and stat_scc < 0.78
                    and stat_drawn_cells < int(round(95 * cell_scale))
                    and f_area >= 0.022
                    and (0.30 * orig_w <= f_cx <= 0.70 * orig_w)
                ):
                    is_centered_anchor = True
                    break

    # 1. Slide canvas accompanied by localized motion (keyed presenter, embedded video, PiP, or side-by-side speaker)
    min_sharp_c = max(6, int(round(12 * cell_scale)))
    min_drawn_c = max(10, int(round(22 * cell_scale)))
    if (localized_motion and union_box is not None and not is_centered_anchor
            and stat_share >= 0.36 and stat_scc >= 0.58
            and stat_sharp_cells >= min_sharp_c and stat_drawn_cells >= min_drawn_c):
        px, py, pw, ph = union_box
        sec_area = locate_section_area(tt, orig_w, orig_h, f0, f1, non_static_cells=non_stat)
        cbox = sec_area.box

        cx0, cy0 = int(cbox[0] * gw / orig_w), int(cbox[1] * gh / orig_h)
        cx1 = max(cx0 + 1, int(round(cbox[2] * gw / orig_w)))
        cy1 = max(cy0 + 1, int(round(cbox[3] * gh / orig_h)))
        outside_crop = np.ones((gh, gw), dtype=bool)
        outside_crop[cy0:cy1, cx0:cx1] = False

        ix0, iy0 = max(cx0, px), max(cy0, py)
        ix1, iy1 = min(cx1, px + pw), min(cy1, py + ph)
        inter_area = max(0, ix1 - ix0) * max(0, iy1 - iy0)
        crop_grid_area = max(1, (cx1 - cx0) * (cy1 - cy0))
        static_outside = int(((tt.blk_ptp[f0:f1].mean(axis=0) > 18) & stat_cells & outside_crop).sum())
        unframed_presenter_cut = (
            sec_area.how == "groups"
            and cbox[1] <= int(0.06 * orig_h)
            and cbox[3] >= int(0.94 * orig_h)
            and ((cbox[0] <= int(0.06 * orig_w) and cx1 < gw - 2 and float(non_stat[:, cx1:].mean()) >= 0.25)
                 or (cbox[2] >= int(0.94 * orig_w) and cx0 > 2 and float(non_stat[:, :cx0].mean()) >= 0.25))
        )
        if inter_area >= 0.60 * crop_grid_area or static_outside >= max(10, int(round(24 * cell_scale))) or unframed_presenter_cut:
            cbox = (0, 0, orig_w, orig_h)
            outside_crop = np.zeros((gh, gw), dtype=bool)

        eff_min_s = min(min_stretch_s, 2.2 if min_subhold_s == 2.0 else min_subhold_s)
        stretches = extract_settled_stretches(
            session, tt, f0, f1, start_s, end_s, outside_crop | non_stat_dil, eff_min_s
        )
        valid_stretches = [(st_s, en_s, seen_s) for st_s, en_s, seen_s in stretches if en_s - st_s >= 0.8]
        if valid_stretches:
            actor_src = ((dyn_freq >= 0.30) | ov_any_seg) if is_flat_diagram_canvas else ((dyn_freq >= 0.10) | ov_any_seg)
            actor_dil = cv2.dilate(actor_src.astype(np.uint8), np.ones((3, 3) if is_flat_diagram_canvas else (5, 5), np.uint8))
            non_static_full = cv2.resize(actor_dil, (orig_w, orig_h), interpolation=cv2.INTER_NEAREST) > 0
            spans_out: list[SpanCandidate] = []
            prev_e = start_s
            for b0 in range(0, len(valid_stretches), 16):
                batch_st = valid_stretches[b0 : b0 + 16]
                ocr_inputs: list[np.ndarray] = []
                pending_meta: list[tuple[float, float, np.ndarray, np.ndarray | None]] = []
                for st_s, en_s, seen_s in batch_st:
                    cap_t = select_sharpest_timestamp(tt, st_s, seen_s, en_s)
                    bgr = session.frame_at(cap_t)
                    if bgr is None:
                        continue
                    if is_live_closeup_frame(tt, cap_t):
                        pending_meta.append((st_s, en_s, remove_black_borders(bgr), None))
                        ocr_inputs.append(np.empty((0, 0, 3), dtype=np.uint8))
                        continue
                    raw_crop = bgr[cbox[1] : cbox[3], cbox[0] : cbox[2]].copy()
                    clean, clean_ocr, static_mask = prepare_slide_crop(
                        raw_crop, non_static_full[cbox[1] : cbox[3], cbox[0] : cbox[2]]
                    )
                    ocr_inputs.append(clean_ocr)
                    pending_meta.append((st_s, en_s, clean, static_mask))

                for ((st_s, en_s, clean, static_mask), ocr_in), txt in zip(
                    zip(pending_meta, ocr_inputs), batch_polarity_read(ocr, ocr_inputs)
                ):
                    if ocr_in.size == 0:
                        spans_out.append(
                            make_candidate(stash, "camera_people", st_s, en_s, (0, 0, orig_w, orig_h), clean, "")
                        )
                        prev_e = en_s
                        continue
                    if st_s - prev_e >= 2.5:
                        gap_d = st_s - prev_e
                        closeup_t = next(
                            (prev_e + gap_d * q for q in (0.50, 0.25, 0.75) if is_live_closeup_frame(tt, prev_e + gap_d * q)),
                            None,
                        )
                        if closeup_t is not None:
                            fr_gap = session.frame_at(closeup_t)
                            if fr_gap is not None:
                                spans_out.append(
                                    make_candidate(
                                        stash, "camera_people", prev_e, st_s,
                                        (0, 0, orig_w, orig_h), remove_black_borders(fr_gap), "",
                                    )
                                )
                        elif is_continuous_interaction_gap(tt, prev_e, st_s, outside_crop | non_stat_dil):
                            mid_g, g_txt = sample_motion_demo_keyframes(session, prev_e, st_s, cbox, ocr)
                            spans_out.append(make_candidate(stash, "motion_demo", prev_e, st_s, cbox, mid_g, g_txt))
                    spans_out.append(make_candidate(stash, "slide_with_motion", st_s, en_s, cbox, clean, txt, static_mask))
                    prev_e = en_s
            if end_s - prev_e >= 2.5 and spans_out:
                tail_d = end_s - prev_e
                tail_cu = next(
                    (prev_e + tail_d * q for q in (0.50, 0.25, 0.75) if is_live_closeup_frame(tt, prev_e + tail_d * q)),
                    None,
                )
                if tail_cu is not None:
                    fr_tail = session.frame_at(tail_cu)
                    if fr_tail is not None:
                        spans_out.append(
                            make_candidate(
                                stash, "camera_people", prev_e, end_s,
                                (0, 0, orig_w, orig_h), remove_black_borders(fr_tail), "",
                            )
                        )
                elif is_continuous_interaction_gap(tt, prev_e, end_s, outside_crop | non_stat_dil):
                    mid_g, g_txt = sample_motion_demo_keyframes(session, prev_e, end_s, cbox, ocr)
                    spans_out.append(make_candidate(stash, "motion_demo", prev_e, end_s, cbox, mid_g, g_txt))
            if spans_out:
                return spans_out

    # 2. Sample frames across the dynamic span and check YuNet faces (NEVER emit speaker without verified faces!)
    dur = max(1.0, end_s - start_s)
    n_samples = min(8, max(3, int(dur / 2.5) + 1))
    sample_frames: list[np.ndarray] = []
    for i in range(n_samples):
        fr = session.frame_at(start_s + dur * (i + 0.5) / n_samples)
        if fr is not None:
            sample_frames.append(fr)

    if mid_frame is None and sample_frames:
        mid_frame = sample_frames[len(sample_frames) // 2]

    face_hits = 0
    prominent_face_hits = 0
    closeup_face_hits = 0
    max_faces_in_frame = 0
    frame_area = max(1.0, float(orig_w * orig_h))
    for fr in sample_frames:
        f_list = detect_faces_yunet(fr)
        f_confident = [f for f in f_list if f[2] >= 0.65]
        if f_confident:
            face_hits += 1
            max_faces_in_frame = max(max_faces_in_frame, len(f_confident))
            if any(sc >= 0.75 and (fw * fh) / frame_area >= 0.020 for (_, _, fw, fh), _, sc in f_confident):
                prominent_face_hits += 1
        if any(_is_closeup_face(fw, fh, sc, orig_w, orig_h) for (_, _, fw, fh), _, sc in f_list):
            closeup_face_hits += 1

    # Drop brief slide-scrubbing bursts (<= 15 s of punctuated jumps with still holds or unrelated jumps, 0 faces)
    s_hi = min(tt.cell_score.shape[0], max(f0 + 1, f1 - 1))
    min_scrub_steps = max(3, int(round(3.0 * tt.fps)))
    if dur <= 15.0 and face_hits == 0 and len(sample_frames) >= 3 and s_hi - f0 >= min_scrub_steps:
        chg_counts = (tt.cell_score[f0:s_hi] >= tt.thresh).sum(axis=(1, 2))
        min_chg_cells = max(2, int(round(2 * cell_scale)))
        cur_c, max_c = 0, 0
        for c_val in chg_counts:
            if int(c_val) >= min_chg_cells:
                cur_c += 1
                max_c = max(max_c, cur_c)
            else:
                cur_c = 0
        if max_c <= max(1, int(round(1.0 * tt.fps))) and int(chg_counts.max()) >= max(10, int(round(25 * cell_scale))):
            return []
        if float(np.median(chg_counts / max(1, gh * gw))) >= 0.45:
            adj_ssims = [compute_ssim(sample_frames[k], sample_frames[k + 1], width=160)
                         for k in range(len(sample_frames) - 1)]
            if max(adj_ssims) < 0.65:
                return []

    if face_hits == 0 and dur >= max(min_stretch_s, 3.5) + 1.5:
        dyn_holds = recover_gap_subholds(session, tt, start_s, end_s, tt.caption_band_mask, max(min_stretch_s, 3.5))
        if dyn_holds:
            cbox_full = (0, 0, orig_w, orig_h)
            hold_crops: list[np.ndarray] = []
            hold_meta: list[tuple[float, float, np.ndarray]] = []
            for hs, he, hseen in dyn_holds:
                h_fr = session.frame_at(select_sharpest_timestamp(tt, hs, hseen, he))
                if h_fr is None:
                    continue
                h_clean = remove_black_borders(h_fr)
                if not is_blank(h_clean):
                    hold_crops.append(h_clean)
                    hold_meta.append((hs, he, h_clean))
            if hold_meta:
                hold_txts = batch_polarity_read(ocr, hold_crops)
                spans_dyn: list[SpanCandidate] = []
                cur_d = start_s
                for (hs, he, h_clean), h_txt in zip(hold_meta, hold_txts):
                    if hs - cur_d >= 2.5 and is_continuous_interaction_gap(tt, cur_d, hs, tt.caption_band_mask):
                        mid_g, g_txt = sample_motion_demo_keyframes(session, cur_d, hs, cbox_full, ocr)
                        spans_dyn.append(make_candidate(stash, "motion_demo", cur_d, hs, cbox_full, mid_g, g_txt))
                    spans_dyn.append(make_candidate(stash, "slide", hs, he, cbox_full, h_clean, h_txt))
                    cur_d = he
                if end_s - cur_d >= 2.5 and is_continuous_interaction_gap(tt, cur_d, end_s, tt.caption_band_mask):
                    mid_g, g_txt = sample_motion_demo_keyframes(session, cur_d, end_s, cbox_full, ocr)
                    spans_dyn.append(make_candidate(stash, "motion_demo", cur_d, end_s, cbox_full, mid_g, g_txt))
                return spans_dyn

    clean_mid = remove_black_borders(mid_frame) if mid_frame is not None else None

    if closeup_face_hits >= max(1, (len(sample_frames) + 1) // 3) or (max_faces_in_frame >= 2 and mean_hpp < 0.46) or (
        prominent_face_hits >= max(2, len(sample_frames) // 2) and mean_scc < 0.68 and mean_hpp < 0.46
    ):
        return [make_candidate(stash, "camera_people", start_s, end_s, (0, 0, orig_w, orig_h), clean_mid, "")]

    texts = batch_polarity_read(ocr, sample_frames)
    combined_text = dedup_ocr_lines(texts)
    word_counts = [len(words_of(t)) for t in texts]
    med_words = float(np.median(word_counts)) if word_counts else 0.0

    is_gallery_talk = face_hits >= 1 and (
        (max_faces_in_frame >= 2 and med_words < 20)
        or (prominent_face_hits >= max(2, len(sample_frames) // 2) and med_words < 22 and mean_scc < 0.75)
        or (face_hits >= max(2, len(sample_frames) // 2) and med_words < 14 and mean_scc < 0.62)
    )
    if (mean_hpp >= 0.44 or med_words >= 16) and not is_gallery_talk:
        kind = "motion_demo"
    elif is_gallery_talk or face_hits >= 1:
        kind = "camera_people"
    else:
        kind = "motion_demo"

    return [make_candidate(stash, kind, start_s, end_s, (0, 0, orig_w, orig_h), clean_mid,
                           "" if kind == "camera_people" else combined_text)]
