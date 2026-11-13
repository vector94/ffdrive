"""Whole-recording timeline signals, clock/caption masks, motion share, and 3-state section decoding."""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from ffdrive.engines.video.sections.session import TIMELINE_FPS, TIMELINE_STEP_S

MIN_BT_THRESH = 16.0
MIN_PX_DELTA = 24
MOTION_RUN_S = 5.0
_FFT_PIXEL_BATCH = 4096


@dataclass
class TimelineTensors:
    frames: np.ndarray  # (N, th, tw) uint8
    cell_score: np.ndarray  # (N-1, gh, gw) float32 step dissimilarity per 8x8 cell
    cell_max: np.ndarray  # (N-1, gh, gw) int16 peak pixel dissimilarity per 8x8 cell
    cut_impulse: np.ndarray  # (N-1,) bool isolated scene-cut impulses
    motion_mask: np.ndarray  # (N, gh, gw) bool sustained-motion cells (>= 2.5 s)
    overlay_mask: np.ndarray  # (N, gh, gw) bool persistent localized overlay cells
    blk_ptp: np.ndarray  # (N, gh, gw) uint8 block dynamic range
    sharp_share: np.ndarray  # (N,) float32 share of high-contrast text/UI blocks
    hpp_comb: np.ndarray  # (N,) float32 horizontal text-line comb score
    scc_score: np.ndarray  # (N,) float32 screen-content flatness + crispness score
    blank_step: np.ndarray  # (N,) bool uniform waiting/blank frame outside overlays
    thresh: float
    px_delta: int
    tw: int
    th: int
    caption_band_mask: np.ndarray = field(default_factory=lambda: np.zeros((1, 1), dtype=bool))


def hpp_text_comb_score(gray: np.ndarray) -> float:
    """Horizontal projection high-pass comb score measuring structured text or UI rows."""
    if gray.size == 0:
        return 0.0
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    hpp = gx.mean(axis=1)
    k = max(3, min(max(7, gray.shape[0] // 14), max(3, gray.shape[0])))
    smooth = cv2.blur(hpp[:, None], (1, k), borderType=cv2.BORDER_REPLICATE)[:, 0]
    comb = np.maximum(0.0, hpp - smooth)
    return float(np.std(comb) / (np.mean(hpp) + 6.0))


def _detect_spectral_widget_overlays(frames: np.ndarray, blk_ptp: np.ndarray) -> np.ndarray:
    """Find persistent clocks, tickers, and fixed webcams via batched pixel-wise temporal FFT power."""
    n, th, tw = frames.shape
    gh, gw = max(1, th // 8), max(1, tw // 8)
    if n < 12 or th < 8 or tw < 8:
        return np.zeros((gh, gw), dtype=bool)

    h8, w8 = gh * 8, gw * 8
    m_steps = n - 1
    d_act = np.zeros((h8, w8), dtype=np.uint32)
    first_act = np.full((h8, w8), m_steps, dtype=np.int32)
    last_act = np.full((h8, w8), -1, dtype=np.int32)

    step_chunk = 128
    for s0 in range(0, m_steps, step_chunk):
        s1 = min(m_steps, s0 + step_chunk)
        a_blk = frames[s0:s1, :h8, :w8]
        b_blk = frames[s0 + 1 : s1 + 1, :h8, :w8]
        chg = np.abs(b_blk.astype(np.int16) - a_blk.astype(np.int16)) > 12
        d_act += chg.sum(axis=0, dtype=np.uint32)
        any_c = chg.any(axis=0)
        if any_c.any():
            first_local = s0 + np.argmax(chg, axis=0)
            last_local = (s1 - 1) - np.argmax(chg[::-1], axis=0)
            first_act = np.where(any_c & (first_local < first_act), first_local, first_act)
            last_act = np.where(any_c & (last_local > last_act), last_local, last_act)

    cand_mask = (d_act >= max(8, int(0.22 * n))) & ((last_act - first_act) >= int(0.55 * m_steps))
    cand_ys, cand_xs = np.nonzero(cand_mask)
    if cand_ys.size == 0 or cand_ys.size > int(0.35 * h8 * w8):
        return np.zeros((gh, gw), dtype=bool)

    freqs = np.fft.rfftfreq(n, d=TIMELINE_STEP_S)
    hf_bins = freqs >= 0.25
    pix_seeds = np.zeros((h8, w8), dtype=bool)
    for p0 in range(0, cand_ys.size, _FFT_PIXEL_BATCH):
        p1 = min(cand_ys.size, p0 + _FFT_PIXEL_BATCH)
        ys_b, xs_b = cand_ys[p0:p1], cand_xs[p0:p1]
        fz = frames[:, ys_b, xs_b].astype(np.float32)
        fz -= fz.mean(axis=0, keepdims=True)
        std_p = fz.std(axis=0)
        spec = np.abs(np.fft.rfft(fz, axis=0)) ** 2
        hf_ratio = spec[hf_bins].sum(axis=0) / (spec[1:].sum(axis=0) + 1e-6)
        valid = (std_p >= 8.0) & (hf_ratio >= 0.45)
        pix_seeds[ys_b[valid], xs_b[valid]] = True

    seed_cells = pix_seeds.reshape(gh, 8, gw, 8).transpose(0, 2, 1, 3).reshape(gh, gw, 64).sum(axis=-1) >= 2
    if not seed_cells.any() or float(seed_cells.mean()) >= 0.35:
        return np.zeros((gh, gw), dtype=bool)

    med_ptp = np.median(blk_ptp, axis=0) > 18
    text_widget = cv2.morphologyEx(med_ptp.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((1, 3), np.uint8))
    n_lbl, labels, stats, _ = cv2.connectedComponentsWithStats(text_widget, connectivity=8)
    expanded = seed_cells.copy()
    for lbl in range(1, n_lbl):
        _, _, cw, ch, area = stats[lbl]
        if area <= int(0.03 * gh * gw) and cw <= 14 and ch <= 5:
            comp = labels == lbl
            if (comp & seed_cells).any():
                expanded |= comp
    return expanded


def _detect_burned_in_caption_or_status_bands(frames: np.ndarray, cell_score: np.ndarray, thresh: float) -> np.ndarray:
    """Find narrow top (<= 11%) or bottom (>= 86%) caption/status strips changing far faster than a still canvas."""
    n, th, tw = frames.shape
    gh, gw = max(1, th // 8), max(1, tw // 8)
    band_mask = np.zeros((gh, gw), dtype=bool)
    if n < 16 or cell_score.shape[0] < 15 or gh < 6:
        return band_mask

    act_freq = (cell_score >= max(10.0, thresh * 0.65)).mean(axis=0)
    top_rows = max(2, int(round(0.11 * gh)))
    bot_start = min(gh - 2, int(round(0.86 * gh)))
    if bot_start <= top_rows:
        return band_mask

    core_freq = act_freq[top_rows:bot_start, :]
    core_p90 = float(np.percentile(core_freq, 90.0))
    if float(np.median(core_freq)) > 0.025 or core_p90 > 0.12:
        return band_mask

    ref_rate = max(0.06, core_p90 * 3.5)
    for r0, r1 in ((0, top_rows), (bot_start, gh)):
        active_cells = act_freq[r0:r1, :] >= ref_rate
        if int(active_cells.sum()) >= 3:
            band_mask[r0:r1, :] |= cv2.dilate(active_cells.astype(np.uint8), np.ones((2, 5), np.uint8)) > 0
    return band_mask


def _extract_temporal_masks(cell_score: np.ndarray, thresh: float, n: int, gh: int, gw: int,
                            spectral_overlay: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Separate discrete scene-cut impulses, sustained motion (>= 2.5 s), and persistent localized overlays."""
    m_steps = n - 1
    changed = cell_score >= thresh
    ch_share = changed.mean(axis=(1, 2))
    cut_impulse = np.zeros(m_steps, dtype=bool)
    for t in range(m_steps):
        nbr = ch_share[max(0, t - 2) : min(m_steps, t + 3)]
        if ch_share[t] >= 0.35 and (float(np.median(nbr)) < 0.22 or float(nbr.min()) < 0.04):
            cut_impulse[t] = True

    act = changed & (~cut_impulse[:, None, None])
    closed = act.copy()
    if m_steps >= 3:
        closed[1:-1] |= act[:-2] & act[2:]
    if m_steps >= 4:
        gap2 = act[:-3] & act[3:]
        closed[1:-2] |= gap2
        closed[2:-1] |= gap2

    motion_mask = np.zeros((n, gh, gw), dtype=bool)
    overlay_mask = np.zeros((n, gh, gw), dtype=bool)
    if spectral_overlay is not None and spectral_overlay.any():
        overlay_mask[:] = spectral_overlay[None, :, :]

    min_ov_len = min(40, max(16, int(0.35 * m_steps)))
    cand_ys, cand_xs = np.nonzero(act.sum(axis=0) >= 3)
    for y, x in zip(cand_ys, cand_xs):
        col = closed[:, y, x]
        t = 0
        while t < m_steps:
            if not col[t]:
                t += 1
                continue
            r1 = t + 1
            while r1 < m_steps and col[r1]:
                r1 += 1
            r_len = r1 - t
            r_act = int(act[t:r1, y, x].sum())
            if r_len >= 5 and r_act >= 3:
                motion_mask[t : r1 + 1, y, x] = True
            if r_len >= min_ov_len and r_act >= max(8, r_len // 2):
                overlay_mask[t : r1 + 1, y, x] = True
            t = r1

    for t in range(n):
        if float(overlay_mask[t].mean()) >= 0.45:
            overlay_mask[t] = spectral_overlay if spectral_overlay is not None else False

    return cut_impulse, motion_mask, overlay_mask


def _blank_steps_outside_overlays(frames: np.ndarray, blk_ptp: np.ndarray, overlay_mask: np.ndarray) -> np.ndarray:
    """Whether each timeline step is a uniform blank/waiting screen outside any persistent overlay."""
    n, th, tw = frames.shape
    gh, gw = overlay_mask.shape[1], overlay_mask.shape[2]
    blank_step = np.zeros(n, dtype=bool)
    k7 = np.ones((7, 7), np.uint8)
    min_bg_cells = max(1, int(0.60 * gh * gw))
    for i in range(n):
        ov_dil = cv2.dilate(overlay_mask[i].astype(np.uint8), k7) > 0 if overlay_mask[i].any() else overlay_mask[i]
        bg_cells = ~ov_dil
        if int(bg_cells.sum()) < min_bg_cells:
            continue
        pix_bg = (cv2.resize(bg_cells.astype(np.uint8), (tw, th), interpolation=cv2.INTER_NEAREST) > 0
                  if ov_dil.any() else slice(None))
        bg_pixels = frames[i][pix_bg]
        if bg_pixels.size == 0:
            continue
        med_i = int(np.median(bg_pixels))
        if (float((np.abs(bg_pixels.astype(np.int16) - med_i) <= 14).mean()) >= 0.985
                and int((blk_ptp[i][bg_cells] > 25).sum()) <= 24):
            blank_step[i] = True
    return blank_step


def compute_timeline_tensors(frames: np.ndarray, keyframe_pts: np.ndarray | None = None) -> TimelineTensors:
    """Compute chunked Birchfield-Tomasi dissimilarity, keyframe-aware noise floor, and overlay/caption masks."""
    if frames.ndim == 3 and (frames.shape[1] < 8 or frames.shape[2] < 8):
        pad_h = max(8, frames.shape[1])
        pad_w = max(8, frames.shape[2])
        frames = np.array([cv2.resize(f, (pad_w, pad_h), interpolation=cv2.INTER_NEAREST) for f in frames], dtype=np.uint8)
    n, th, tw = frames.shape
    gh, gw = max(1, th // 8), max(1, tw // 8)

    blocks = frames[:, : gh * 8, : gw * 8].reshape(n, gh, 8, gw, 8).transpose(0, 1, 3, 2, 4).reshape(n, gh, gw, 64)
    blk_ptp = np.ptp(blocks, axis=-1)

    flat_share = (blk_ptp <= 6).mean(axis=(1, 2))
    sharp_share = (blk_ptp >= 75).mean(axis=(1, 2)).astype(np.float32)
    mid_tex_share = ((blk_ptp >= 12) & (blk_ptp <= 55)).mean(axis=(1, 2))
    scc_score = np.clip(flat_share + 2.0 * sharp_share - 1.2 * mid_tex_share, 0.0, 1.0).astype(np.float32)
    hpp_comb = np.array([hpp_text_comb_score(frames[i]) for i in range(n)], dtype=np.float32)

    if n < 2:
        ov0 = np.zeros((n, gh, gw), dtype=bool)
        return TimelineTensors(
            frames=frames, cell_score=np.zeros((1, gh, gw), dtype=np.float32),
            cell_max=np.zeros((1, gh, gw), dtype=np.int16), cut_impulse=np.zeros(1, dtype=bool),
            motion_mask=np.zeros((n, gh, gw), dtype=bool), overlay_mask=ov0, blk_ptp=blk_ptp,
            sharp_share=sharp_share, hpp_comb=hpp_comb, scc_score=scc_score,
            blank_step=_blank_steps_outside_overlays(frames, blk_ptp, ov0),
            thresh=MIN_BT_THRESH, px_delta=MIN_PX_DELTA, tw=tw, th=th,
            caption_band_mask=np.zeros((gh, gw), dtype=bool),
        )

    spectral_ov = _detect_spectral_widget_overlays(frames, blk_ptp)

    # Slice in 256-step chunks so multi-hour recordings stay under 100 MB of working memory
    k3 = np.ones((3, 3), np.uint8)
    cell_score = np.empty((n - 1, gh, gw), dtype=np.float32)
    cell_max = np.empty((n - 1, gh, gw), dtype=np.int16)
    step_chunk = 256
    for c0 in range(0, n - 1, step_chunk):
        c1 = min(n - 1, c0 + step_chunk)
        sub_f = frames[c0 : c1 + 1]
        f_max = np.array([cv2.dilate(f, k3) for f in sub_f], dtype=np.int16)
        f_min = np.array([cv2.erode(f, k3) for f in sub_f], dtype=np.int16)
        fi_i16 = sub_f.astype(np.int16)
        d_ab = np.maximum(0, np.maximum(fi_i16[1:] - f_max[:-1], f_min[:-1] - fi_i16[1:]))
        d_ba = np.maximum(0, np.maximum(fi_i16[:-1] - f_max[1:], f_min[1:] - fi_i16[:-1]))
        diffs = np.maximum(d_ab, d_ba)
        cells = diffs[:, : gh * 8, : gw * 8].reshape(c1 - c0, gh, 8, gw, 8).transpose(0, 1, 3, 2, 4).reshape(c1 - c0, gh, gw, 64)
        top_k = min(4, cells.shape[-1])
        cell_score[c0:c1] = np.partition(cells, -top_k, axis=-1)[..., -top_k:].mean(axis=-1).astype(np.float32)
        cell_max[c0:c1] = cells.max(axis=-1)

    _, _, ov_init = _extract_temporal_masks(cell_score, MIN_BT_THRESH, n, gh, gw, spectral_overlay=spectral_ov)
    ov_any = cv2.dilate(ov_init.any(axis=0).astype(np.uint8), k3) > 0
    bg_mask = ~ov_any if int((~ov_any).sum()) >= max(1, int(0.40 * gh * gw)) else np.ones((gh, gw), dtype=bool)

    quiet_noise = min(float(np.percentile(np.percentile(cell_score[:, bg_mask], 99.0, axis=1), 50)), 20.0)
    quiet_max_px = min(float(np.percentile(np.percentile(cell_max[:, bg_mask], 99.8, axis=1), 50)), 36.0)

    kf_bt_noise = 0.0
    kf_px_noise = 0.0
    if keyframe_pts is not None and len(keyframe_pts) >= 2:
        for t_kf in keyframe_pts:
            if 1.0 <= t_kf <= (n - 2) * TIMELINE_STEP_S:
                center = int(round(t_kf * TIMELINE_FPS))
                for s_idx in range(max(0, center - 2), min(n - 1, center + 2)):
                    bg_top = float(cell_score[s_idx, bg_mask].max())
                    if 6.0 <= bg_top <= 30.0:
                        kf_bt_noise = max(kf_bt_noise, bg_top)
                        kf_px_noise = max(kf_px_noise, min(38.0, float(cell_max[s_idx, bg_mask].max())))

    thresh = max(MIN_BT_THRESH, quiet_noise * 1.6 + 11.0, kf_bt_noise * 1.15 + 1.5)
    px_delta = max(MIN_PX_DELTA, int(round(quiet_max_px * 1.8 + 16.0)), int(round(kf_px_noise * 1.25 + 6.0)))

    caption_band = _detect_burned_in_caption_or_status_bands(frames, cell_score, thresh)
    cut_impulse, motion_mask, overlay_mask = _extract_temporal_masks(
        cell_score, thresh, n, gh, gw, spectral_overlay=spectral_ov | caption_band,
    )
    blank_step = _blank_steps_outside_overlays(frames, blk_ptp, overlay_mask)

    return TimelineTensors(
        frames=frames, cell_score=cell_score, cell_max=cell_max, cut_impulse=cut_impulse,
        motion_mask=motion_mask, overlay_mask=overlay_mask, blk_ptp=blk_ptp, sharp_share=sharp_share,
        hpp_comb=hpp_comb, scc_score=scc_score, blank_step=blank_step, thresh=thresh, px_delta=px_delta,
        tw=tw, th=th, caption_band_mask=caption_band,
    )


def decode_regimes_viterbi(tt: TimelineTensors) -> list[tuple[int, int, str]]:
    """Decode timeline steps into `{blank, static, dynamic}` visual sections without chattering."""
    n, gh, gw = tt.motion_mask.shape
    if n <= 4:
        return [(0, n, "blank" if bool(tt.blank_step.all()) else "static")]

    is_dyn = np.zeros(n, dtype=bool)
    m_steps = tt.cell_score.shape[0]
    k3 = np.ones((3, 3), np.uint8)

    for t in range(n):
        if tt.blank_step[t]:
            continue
        ov_dil = cv2.dilate(tt.overlay_mask[t].astype(np.uint8), k3) > 0
        t_step = min(m_steps - 1, t)
        non_ov_step = (((tt.cell_score[t_step] >= tt.thresh) & (~ov_dil))
                       if not tt.cut_impulse[t_step] else np.zeros((gh, gw), dtype=bool))
        dyn_cells = tt.motion_mask[t] | non_ov_step
        ys, xs = np.nonzero(dyn_cells)
        area_share = len(ys) / max(1, gh * gw)
        hspan = (ys.max() - ys.min() + 1) / gh if len(ys) else 0.0
        wspan = (xs.max() - xs.min() + 1) / gw if len(xs) else 0.0
        wide_motion = ((area_share >= 0.020 and (hspan >= 0.32 or wspan >= 0.32))
                       or (area_share >= 0.012 and hspan >= 0.45 and wspan >= 0.45)
                       or area_share >= 0.065)
        natural_cam = tt.scc_score[t] < 0.46 and area_share >= 0.006
        if wide_motion or natural_cam:
            is_dyn[t] = True

    cost_emit = np.empty((n, 3), dtype=np.float64)
    for t in range(n):
        if tt.blank_step[t]:
            cost_emit[t] = [0.0, 2.2, 2.6]
        elif is_dyn[t]:
            cost_emit[t] = [3.0, 1.25, 0.0]
        else:
            cost_emit[t] = [3.0, 0.0, 0.68]

    trans = np.array([[0.0, 1.8, 2.2], [1.8, 0.0, 4.4], [2.2, 4.4, 0.0]], dtype=np.float64)
    dp = np.zeros((n, 3), dtype=np.float64)
    back = np.zeros((n, 3), dtype=np.int32)
    dp[0] = cost_emit[0]
    for t in range(1, n):
        for s_cur in range(3):
            totals = dp[t - 1] + trans[:, s_cur]
            best_prev = int(np.argmin(totals))
            dp[t, s_cur] = totals[best_prev] + cost_emit[t, s_cur]
            back[t, s_cur] = best_prev

    states = np.zeros(n, dtype=np.int32)
    states[-1] = int(np.argmin(dp[-1]))
    for t in range(n - 2, -1, -1):
        states[t] = back[t + 1, states[t + 1]]

    names = ("blank", "static", "dynamic")
    runs: list[tuple[int, int, str]] = []
    i = 0
    while i < n:
        j = i + 1
        while j < n and states[j] == states[i]:
            j += 1
        runs.append((i, j, names[int(states[i])]))
        i = j
    return runs


def compute_motion_share(tt: TimelineTensors, duration_s: float, speaker_intervals: list[tuple[float, float]]) -> float:
    """Share of `duration_s` spent in runs of >= 5.0 s of unmasked screen motion (excluding speaker-only shots)."""
    if duration_s <= 0.0 or len(tt.frames) < 2:
        return 0.0
    m_steps = tt.cell_score.shape[0]
    k3 = np.ones((3, 3), np.uint8)
    moving_step = np.zeros(m_steps, dtype=bool)
    for s in range(m_steps):
        if tt.blank_step[s] or tt.cut_impulse[s]:
            continue
        t_mid = (s + 0.5) * TIMELINE_STEP_S
        if any(a - 0.25 <= t_mid <= b + 0.25 for a, b in speaker_intervals):
            continue
        ov_dil = cv2.dilate((tt.overlay_mask[s] | tt.caption_band_mask).astype(np.uint8), k3) > 0
        if int(((tt.cell_score[s] >= tt.thresh) & (~ov_dil)).sum()) >= 2:
            moving_step[s] = True

    raw_moving = moving_step.copy()
    if m_steps >= 3:
        moving_step[1:-1] |= moving_step[:-2] & moving_step[2:]

    motion_s = 0.0
    i = 0
    while i < m_steps:
        if not moving_step[i]:
            i += 1
            continue
        j = i + 1
        while j < m_steps and moving_step[j]:
            j += 1
        run_s = (j - i) * TIMELINE_STEP_S
        if run_s >= MOTION_RUN_S and int(raw_moving[i:j].sum()) >= 0.80 * (j - i):
            motion_s += run_s
        i = j
    return float(min(1.0, max(0.0, motion_s / duration_s)))
