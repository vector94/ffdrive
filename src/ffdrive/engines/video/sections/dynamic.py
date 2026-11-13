"""Dynamic-section classification: slides accompanied by localized motion, live camera speakers, and screen demos."""

from __future__ import annotations

import cv2
import numpy as np

from ffdrive.core.words import words_of
from ffdrive.engines.ocr.interface import OcrEngine
from ffdrive.engines.video.sections.area import (
    compute_ssim,
    locate_section_area,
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
    select_sharpest_timestamp,
)
from ffdrive.engines.video.sections.timeline import TimelineTensors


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
    yfaces = detect_faces_yunet(clean_img)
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
                            min_stretch_s: float) -> list[SpanCandidate]:
    """Separate slides with embedded video / PiP / side-by-side speaker, UI demos, and live camera shots."""
    orig_w, orig_h = session.width, session.height
    gh, gw = tt.motion_mask.shape[1], tt.motion_mask.shape[2]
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
    non_stat_dil = cv2.dilate(non_stat.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    stat_cells = ~non_stat_dil
    stat_share = float(stat_cells.mean())

    stat_scc = 0.0
    stat_sharp_cells = 0
    stat_drawn_cells = 0
    if stat_share >= 0.42:
        stat_ptp = tt.blk_ptp[f0:f1][:, stat_cells]
        s_flat = float((stat_ptp <= 6).mean())
        s_sharp = float((stat_ptp >= 75).mean())
        s_mid = float(((stat_ptp >= 12) & (stat_ptp <= 55)).mean())
        stat_scc = float(np.clip(s_flat + 2.0 * s_sharp - 1.2 * s_mid, 0.0, 1.0))
        med_ptp = np.median(tt.blk_ptp[f0:f1], axis=0)
        stat_sharp_cells = int((med_ptp[stat_cells] >= 55).sum())
        stat_drawn_cells = int((med_ptp[stat_cells] > 18).sum())

    localized_motion = False
    union_box: tuple[int, int, int, int] | None = None
    if sig_boxes:
        ux0, uy0 = min(b[0] for b in sig_boxes), min(b[1] for b in sig_boxes)
        ux1, uy1 = max(b[0] + b[2] for b in sig_boxes), max(b[1] + b[3] for b in sig_boxes)
        uw, uh = ux1 - ux0, uy1 - uy0
        union_box = (ux0, uy0, uw, uh)
        localized_motion = (uw / gw <= 0.52) or ((uw * uh) / max(1, gh * gw) <= 0.55 and uh / gh <= 0.72)

    mid_frame = session.frame_at((start_s + end_s) * 0.5)
    is_centered_anchor = False
    if localized_motion and mid_frame is not None and stat_scc < 0.78 and stat_drawn_cells < 95:
        for (fx, _, fw, fh), _, fscore in detect_faces_yunet(mid_frame):
            f_area = (fw * fh) / max(1.0, float(orig_w * orig_h))
            f_cx = fx + fw * 0.5
            if fscore >= 0.75 and f_area >= 0.022 and (0.30 * orig_w <= f_cx <= 0.70 * orig_w):
                is_centered_anchor = True
                break

    # 1. Slide canvas accompanied by localized motion (embedded video, large PiP webcam, or side-by-side speaker pane)
    if (localized_motion and union_box is not None and not is_centered_anchor
            and stat_share >= 0.42 and stat_scc >= 0.62 and stat_sharp_cells >= 16 and stat_drawn_cells >= 28):
        px, py, pw, ph = union_box
        cbox = locate_section_area(tt, orig_w, orig_h, f0, f1, non_static_cells=non_stat).box
        if cbox == (0, 0, orig_w, orig_h) and ph / gh >= 0.72 and 0.18 <= pw / gw <= 0.50:
            if px <= 2:
                cbox = (int(round((px + pw) * orig_w / gw)), 0, orig_w, orig_h)
            elif px + pw >= gw - 2:
                cbox = (0, 0, int(round(px * orig_w / gw)), orig_h)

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
        if inter_area >= 0.55 * crop_grid_area or static_outside >= 24:
            cbox = (0, 0, orig_w, orig_h)
            outside_crop = np.zeros((gh, gw), dtype=bool)

        stretches = extract_settled_stretches(
            session, tt, f0, f1, start_s, end_s, outside_crop | non_stat_dil, min_stretch_s
        )
        settled_cov = sum(max(0.0, en_s - st_s) for st_s, en_s, _ in stretches if en_s - st_s >= 0.5)
        if settled_cov >= 0.65 * max(0.5, end_s - start_s):
            non_static_full = cv2.resize(non_stat_dil.astype(np.uint8), (orig_w, orig_h), interpolation=cv2.INTER_NEAREST) > 0
            ocr_inputs: list[np.ndarray] = []
            pending_meta = []
            for st_s, en_s, seen_s in stretches:
                if en_s - st_s < 0.5:
                    continue
                cap_t = select_sharpest_timestamp(tt, st_s, seen_s, en_s)
                bgr = session.frame_at(cap_t)
                if bgr is None:
                    continue
                raw_crop = bgr[cbox[1] : cbox[3], cbox[0] : cbox[2]].copy()
                ocr_crop = raw_crop.copy()
                crop_non_stat = non_static_full[cbox[1] : cbox[3], cbox[0] : cbox[2]]
                static_mask = ~crop_non_stat
                if crop_non_stat.shape == ocr_crop.shape[:2] and crop_non_stat.any():
                    bg_fill = (np.median(ocr_crop[static_mask], axis=0).astype(np.uint8)
                               if static_mask.any() else np.median(ocr_crop, axis=(0, 1)).astype(np.uint8))
                    ocr_crop[crop_non_stat] = bg_fill

                clean, (rx0, ry0, rx1, ry1) = remove_black_borders_with_box(raw_crop)
                clean_ocr = ocr_crop[ry0:ry1, rx0:rx1]
                static_mask = static_mask[ry0:ry1, rx0:rx1]
                ocr_inputs.append(clean_ocr)
                pending_meta.append((st_s, en_s, clean, static_mask))

            spans_out: list[SpanCandidate] = []
            prev_e = start_s
            for (st_s, en_s, clean, static_mask), txt in zip(pending_meta, batch_polarity_read(ocr, ocr_inputs)):
                if st_s - prev_e >= 2.2 and is_continuous_interaction_gap(tt, prev_e, st_s, outside_crop | non_stat_dil):
                    mid_g, g_txt = sample_motion_demo_keyframes(session, prev_e, st_s, cbox, ocr)
                    spans_out.append(make_candidate(stash, "motion_demo", prev_e, st_s, cbox, mid_g, g_txt))
                spans_out.append(make_candidate(stash, "slide_with_motion", st_s, en_s, cbox, clean, txt, static_mask))
                prev_e = en_s
            if end_s - prev_e >= 2.2 and spans_out and is_continuous_interaction_gap(
                tt, prev_e, end_s, outside_crop | non_stat_dil
            ):
                mid_g, g_txt = sample_motion_demo_keyframes(session, prev_e, end_s, cbox, ocr)
                spans_out.append(make_candidate(stash, "motion_demo", prev_e, end_s, cbox, mid_g, g_txt))
            if spans_out:
                return spans_out

    # 2. Sample frames across the dynamic span and check YuNet faces before running full-frame OCR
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
    max_faces_in_frame = 0
    frame_area = max(1.0, float(orig_w * orig_h))
    for fr in sample_frames:
        f_list = detect_faces_yunet(fr)
        if f_list:
            face_hits += 1
            max_faces_in_frame = max(max_faces_in_frame, len(f_list))
            if any(sc >= 0.75 and (fw * fh) / frame_area >= 0.020 for (_, _, fw, fh), _, sc in f_list):
                prominent_face_hits += 1

    # Drop brief slide-scrubbing bursts (<= 15 s of punctuated jumps with still holds or unrelated jumps, 0 faces)
    s_hi = min(tt.cell_score.shape[0], max(f0 + 1, f1 - 1))
    if dur <= 15.0 and face_hits == 0 and len(sample_frames) >= 3 and s_hi - f0 >= 6:
        chg_counts = (tt.cell_score[f0:s_hi] >= tt.thresh).sum(axis=(1, 2))
        cur_c, max_c = 0, 0
        for c_val in chg_counts:
            if int(c_val) >= 2:
                cur_c += 1
                max_c = max(max_c, cur_c)
            else:
                cur_c = 0
        if max_c <= 2 and int(chg_counts.max()) >= 25:
            return []
        if float(np.median(chg_counts / max(1, gh * gw))) >= 0.45:
            adj_ssims = [compute_ssim(sample_frames[k], sample_frames[k + 1], width=160)
                         for k in range(len(sample_frames) - 1)]
            if max(adj_ssims) < 0.65:
                return []

    clean_mid = remove_black_borders(mid_frame) if mid_frame is not None else None

    if (max_faces_in_frame >= 2 and mean_hpp < 0.46) or (
        prominent_face_hits >= max(2, len(sample_frames) // 2) and mean_scc < 0.68 and mean_hpp < 0.46
    ):
        return [make_candidate(stash, "camera_people", start_s, end_s, (0, 0, orig_w, orig_h), clean_mid, "")]

    texts = batch_polarity_read(ocr, sample_frames)
    combined_text = dedup_ocr_lines(texts)
    word_counts = [len(words_of(t)) for t in texts]
    med_words = float(np.median(word_counts)) if word_counts else 0.0

    is_gallery_talk = (
        (max_faces_in_frame >= 2 and med_words < 20)
        or (prominent_face_hits >= max(2, len(sample_frames) // 2) and med_words < 22 and mean_scc < 0.75)
        or (face_hits >= max(2, len(sample_frames) // 2) and med_words < 14 and mean_scc < 0.62)
    )
    if (mean_hpp >= 0.44 or med_words >= 16) and not is_gallery_talk:
        kind = "motion_demo"
    elif is_gallery_talk or face_hits >= 1:
        kind = "camera_people"
    elif mean_scc >= 0.45 or mean_sharp >= 0.05 or med_words >= 10 or mean_hpp >= 0.38:
        kind = "motion_demo"
    else:
        kind = "camera_people"

    return [make_candidate(stash, kind, start_s, end_s, (0, 0, orig_w, orig_h), clean_mid,
                           "" if kind == "camera_people" else combined_text)]
