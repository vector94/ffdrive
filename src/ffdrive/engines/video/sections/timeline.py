"""Whole-recording timeline signals, clock/caption masks, motion share, and visual-section decoding."""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from ffdrive.engines.video.sections.attention import compute_timeline_self_attention
from ffdrive.engines.video.sections.session import TIMELINE_FPS, TimelineFrames

MIN_BT_THRESH = 16.0
MIN_PX_DELTA = 24
MOTION_RUN_S = 5.0
_FFT_PIXEL_BATCH = 4096
_STREAM_CHUNK = 64


@dataclass
class TimelineTensors:
    frames: np.ndarray | TimelineFrames  # (N, th, tw) uint8 luma (disk-backed or ndarray)
    cell_score: np.ndarray  # (N-1, gh, gw) float16 step dissimilarity per 8x8 cell
    cell_max: np.ndarray  # (N-1, gh, gw) uint8 peak pixel dissimilarity per 8x8 cell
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
    focus_scores: np.ndarray = field(default_factory=lambda: np.zeros(1, dtype=np.float32))
    phase_dx: np.ndarray = field(default_factory=lambda: np.zeros(1, dtype=np.float32))
    phase_dy: np.ndarray = field(default_factory=lambda: np.zeros(1, dtype=np.float32))
    phase_conf: np.ndarray = field(default_factory=lambda: np.zeros(1, dtype=np.float32))
    frame_keys: np.ndarray = field(default_factory=lambda: np.zeros((0, 64), dtype=np.float32))
    attn_novelty: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float32))
    plateau_coherence: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float32))
    fps: float = TIMELINE_FPS

    @property
    def step_s(self) -> float:
        return 1.0 / self.fps

    def bgr_frame(self, idx: int) -> np.ndarray:
        """3-channel BGR timeline frame at `idx` (`yuv420p` when streamed, else grey-to-BGR)."""
        if isinstance(self.frames, TimelineFrames):
            return self.frames.bgr(idx)
        g = self.frames[idx]
        return cv2.cvtColor(g, cv2.COLOR_GRAY2BGR) if g.ndim == 2 else g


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


def _detect_spectral_widget_overlays(
    frames: np.ndarray | TimelineFrames,
    blk_ptp: np.ndarray,
    d_act: np.ndarray,
    first_act: np.ndarray,
    last_act: np.ndarray,
    fps: float = TIMELINE_FPS,
) -> np.ndarray:
    """Find persistent clocks, tickers, and fixed webcams via online Welch Hann-windowed periodograms (`O(1)` RAM)."""
    n, th, tw = frames.shape
    gh, gw = max(1, th // 8), max(1, tw // 8)
    min_n = max(8, int(round(6.0 * fps)))
    if n < min_n or th < 8 or tw < 8:
        return np.zeros((gh, gw), dtype=bool)

    h8, w8 = gh * 8, gw * 8
    m_steps = n - 1
    step_s = 1.0 / fps
    min_span = min(max(8, int(round(20.0 * fps))), int(0.55 * m_steps))
    min_ticks = max(8, min(24, int(0.44 * (n / fps))))
    cand_mask = (d_act >= min_ticks) & ((last_act - first_act) >= min_span)
    cand_ys, cand_xs = np.nonzero(cand_mask)
    if cand_ys.size == 0 or cand_ys.size > int(0.35 * h8 * w8):
        return np.zeros((gh, gw), dtype=bool)

    target_win = max(16, int(round(32.0 * fps / 2.0)) * 2)
    win_len = min(n, target_win)
    stride = max(max(8, int(round(8.0 * fps))), win_len // 2)
    starts = [0] if n <= win_len else list(range(0, n - win_len + 1, stride))
    if n > win_len and starts[-1] != n - win_len:
        starts.append(n - win_len)

    hann = np.hanning(win_len).astype(np.float32)[:, None] if n > target_win else np.ones((win_len, 1), dtype=np.float32)
    freqs = np.fft.rfftfreq(win_len, d=step_s)
    hf_bins = freqs >= 0.25

    hf_acc = np.zeros(cand_ys.size, dtype=np.float32)
    tot_acc = np.zeros(cand_ys.size, dtype=np.float32)
    max_std = np.zeros(cand_ys.size, dtype=np.float32)

    for w0 in starts:
        sub = frames[w0 : w0 + win_len]
        for p0 in range(0, cand_ys.size, _FFT_PIXEL_BATCH):
            p1 = min(cand_ys.size, p0 + _FFT_PIXEL_BATCH)
            ys_b, xs_b = cand_ys[p0:p1], cand_xs[p0:p1]
            fz = sub[:, ys_b, xs_b].astype(np.float32)
            fz -= fz.mean(axis=0, keepdims=True)
            std_p = fz.std(axis=0)
            np.maximum(max_std[p0:p1], std_p, out=max_std[p0:p1])
            spec = (np.abs(np.fft.rfft(fz * hann, axis=0)) ** 2).astype(np.float32)
            active_w = std_p >= 6.0
            if active_w.any():
                hf_acc[p0:p1] += np.where(active_w, spec[hf_bins].sum(axis=0), 0.0)
                tot_acc[p0:p1] += np.where(active_w, spec[1:].sum(axis=0), 0.0)

    hf_ratio = hf_acc / (tot_acc + 1e-6)
    valid = (max_std >= 8.0) & (hf_ratio >= 0.45)
    pix_seeds = np.zeros((h8, w8), dtype=bool)
    pix_seeds[cand_ys[valid], cand_xs[valid]] = True

    seed_cells = pix_seeds.reshape(gh, 8, gw, 8).transpose(0, 2, 1, 3).reshape(gh, gw, 64).sum(axis=-1) >= 2
    if not seed_cells.any() or float(seed_cells.mean()) >= 0.35:
        return np.zeros((gh, gw), dtype=bool)

    med_sample_stride = max(1, len(blk_ptp) // 512)
    med_ptp = np.median(blk_ptp[::med_sample_stride], axis=0) > 18
    text_widget = cv2.morphologyEx(med_ptp.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((1, 3), np.uint8))
    n_lbl, labels, stats, _ = cv2.connectedComponentsWithStats(text_widget, connectivity=8)
    px_scale = max(1.0, tw / 640.0)
    max_cw = int(round(14 * px_scale))
    max_ch = int(round(5 * px_scale))
    expanded = seed_cells.copy()
    for lbl in range(1, n_lbl):
        _, _, cw, ch, area = stats[lbl]
        if area <= int(0.03 * gh * gw) and cw <= max_cw and ch <= max_ch:
            comp = labels == lbl
            if (comp & seed_cells).any():
                expanded |= comp
    return expanded


def _detect_burned_in_caption_or_status_bands(
    n: int, th: int, tw: int, cell_score: np.ndarray, thresh: float, fps: float = TIMELINE_FPS
) -> np.ndarray:
    """Find narrow top (<= 11%) or bottom (>= 86%) caption/status strips changing far faster than a still canvas."""
    gh, gw = max(1, th // 8), max(1, tw // 8)
    band_mask = np.zeros((gh, gw), dtype=bool)
    min_n = max(8, int(round(8.0 * fps)))
    if n < min_n or cell_score.shape[0] < min_n - 1 or gh < 6:
        return band_mask

    gate = np.float16(max(10.0, thresh * 0.65))
    act_counts = np.zeros((gh, gw), dtype=np.int32)
    m_steps = cell_score.shape[0]
    for s0 in range(0, m_steps, 512):
        s1 = min(m_steps, s0 + 512)
        act_counts += (cell_score[s0:s1] >= gate).sum(axis=0, dtype=np.int32)
    act_freq = act_counts.astype(np.float32) / max(1, m_steps)

    top_rows = max(2, int(round(0.11 * gh)))
    bot_start = min(gh - 2, int(round(0.86 * gh)))
    if bot_start <= top_rows:
        return band_mask

    core_freq = act_freq[top_rows:bot_start, :]
    core_p90 = float(np.percentile(core_freq, 90.0))
    if float(np.median(core_freq)) > 0.025 or core_p90 > 0.12:
        return band_mask

    ref_rate = max(0.06 * (2.0 / fps), core_p90 * 3.5)
    min_active = max(2, int(round(3 * (tw * th) / (640.0 * 360.0))))
    for r0, r1 in ((0, top_rows), (bot_start, gh)):
        active_cells = act_freq[r0:r1, :] >= ref_rate
        if int(active_cells.sum()) >= min_active:
            band_mask[r0:r1, :] |= cv2.dilate(active_cells.astype(np.uint8), np.ones((2, 5), np.uint8)) > 0
    return band_mask


def _extract_temporal_masks(cell_score: np.ndarray, thresh: float, n: int, gh: int, gw: int,
                            spectral_overlay: np.ndarray | None = None,
                            fps: float = TIMELINE_FPS) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Separate discrete scene-cut impulses, sustained motion (>= 2.5 s), and persistent localized overlays."""
    m_steps = n - 1
    changed = cell_score >= np.float16(thresh)
    ch_share = changed.mean(axis=(1, 2))
    cut_impulse = np.zeros(m_steps, dtype=bool)
    half_w = max(2, int(round(1.0 * fps)))
    for t in range(m_steps):
        nbr = ch_share[max(0, t - half_w) : min(m_steps, t + half_w + 1)]
        if ch_share[t] >= 0.35 and (float(np.median(nbr)) < 0.22 or float(nbr.min()) < 0.04):
            cut_impulse[t] = True

    act = changed & (~cut_impulse[:, None, None])
    closed = act.copy()
    max_gap = max(1, int(round(1.0 * fps)))
    for g in range(1, max_gap + 1):
        if m_steps >= g + 2:
            bridged = act[: -g - 1] & act[g + 1 :]
            for k in range(1, g + 1):
                closed[k : m_steps - g - 1 + k] |= bridged

    motion_mask = np.zeros((n, gh, gw), dtype=bool)
    overlay_mask = np.zeros((n, gh, gw), dtype=bool)
    if spectral_overlay is not None and spectral_overlay.any():
        overlay_mask[:] = spectral_overlay[None, :, :]

    min_mot_len = max(2, int(round(2.5 * fps)))
    min_ov_len = min(max(8, int(round(20.0 * fps))), max(max(4, int(round(8.0 * fps))), int(0.35 * m_steps)))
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
            if r_len >= min_mot_len and r_act >= 3:
                motion_mask[t : r1 + 1, y, x] = True
            if r_len >= min_ov_len and r_act >= max(8, int(r_len / fps)):
                overlay_mask[t : r1 + 1, y, x] = True
            t = r1

    for t in range(n):
        if float(overlay_mask[t].mean()) >= 0.45:
            overlay_mask[t] = spectral_overlay if spectral_overlay is not None else False

    return cut_impulse, motion_mask, overlay_mask


def _blank_steps_outside_overlays(
    frames: np.ndarray | TimelineFrames, blk_ptp: np.ndarray, overlay_mask: np.ndarray
) -> np.ndarray:
    """Whether each timeline step is a uniform blank/waiting screen outside any persistent overlay."""
    n, th, tw = frames.shape
    gh, gw = overlay_mask.shape[1], overlay_mask.shape[2]
    blank_step = np.zeros(n, dtype=bool)
    k7 = np.ones((7, 7), np.uint8)
    min_bg_cells = max(1, int(0.60 * gh * gw))
    max_ptp_cells = max(8, int(round(24 * (tw * th) / (640.0 * 360.0))))
    for c0 in range(0, n, _STREAM_CHUNK):
        c1 = min(n, c0 + _STREAM_CHUNK)
        sub_f = frames[c0:c1]
        for i in range(c0, c1):
            frame_i = sub_f[i - c0]
            ov_dil = cv2.dilate(overlay_mask[i].astype(np.uint8), k7) > 0 if overlay_mask[i].any() else overlay_mask[i]
            bg_cells = ~ov_dil
            if int(bg_cells.sum()) < min_bg_cells:
                continue
            pix_bg = (cv2.resize(bg_cells.astype(np.uint8), (tw, th), interpolation=cv2.INTER_NEAREST) > 0
                      if ov_dil.any() else slice(None))
            bg_pixels = frame_i[pix_bg]
            if bg_pixels.size == 0:
                continue
            med_i = int(np.median(bg_pixels))
            if (float((np.abs(bg_pixels.astype(np.int16) - med_i) <= 14).mean()) >= 0.985
                    and int((blk_ptp[i][bg_cells] > 25).sum()) <= max_ptp_cells):
                blank_step[i] = True
    return blank_step


def _phase_roi(frame_gray: np.ndarray, py0: int, py1: int, px0: int, px1: int) -> np.ndarray:
    sub = frame_gray[py0:py1, px0:px1]
    small = cv2.resize(sub, (256, 128), interpolation=cv2.INTER_AREA).astype(np.float32)
    small -= float(small.mean())
    return small


def compute_timeline_tensors(
    frames: np.ndarray | TimelineFrames,
    keyframe_pts: np.ndarray | None = None,
    *,
    fps: float = TIMELINE_FPS,
    use_attention: bool = True,
) -> TimelineTensors:
    """Compute streaming `uint8` Birchfield-Tomasi dissimilarity, phase correlation, and Welch overlay masks."""
    fps = float(fps)
    step_s = 1.0 / fps
    if isinstance(frames, np.ndarray) and frames.ndim == 3 and (frames.shape[1] < 8 or frames.shape[2] < 8):
        pad_h = max(8, frames.shape[1])
        pad_w = max(8, frames.shape[2])
        frames = np.array([cv2.resize(f, (pad_w, pad_h), interpolation=cv2.INTER_NEAREST) for f in frames], dtype=np.uint8)

    n, th, tw = frames.shape
    gh, gw = max(1, th // 8), max(1, tw // 8)
    h8, w8 = gh * 8, gw * 8

    blk_ptp = np.empty((n, gh, gw), dtype=np.uint8)
    sharp_share = np.empty(n, dtype=np.float32)
    scc_score = np.empty(n, dtype=np.float32)
    hpp_comb = np.empty(n, dtype=np.float32)
    focus_scores = np.empty(n, dtype=np.float32)

    for c0 in range(0, n, _STREAM_CHUNK):
        c1 = min(n, c0 + _STREAM_CHUNK)
        sub = frames[c0:c1, :h8, :w8]
        blocks = sub.reshape(c1 - c0, gh, 8, gw, 8).transpose(0, 1, 3, 2, 4).reshape(c1 - c0, gh, gw, 64)
        sub_ptp = blocks.max(axis=-1) - blocks.min(axis=-1)
        blk_ptp[c0:c1] = sub_ptp
        flat_s = (sub_ptp <= 6).mean(axis=(1, 2))
        sharp_s = (sub_ptp >= 75).mean(axis=(1, 2)).astype(np.float32)
        mid_s = ((sub_ptp >= 12) & (sub_ptp <= 55)).mean(axis=(1, 2))
        sharp_share[c0:c1] = sharp_s
        scc_score[c0:c1] = np.clip(flat_s + 2.0 * sharp_s - 1.2 * mid_s, 0.0, 1.0).astype(np.float32)
        for k in range(c1 - c0):
            fk = sub[k]
            hpp_comb[c0 + k] = hpp_text_comb_score(fk)
            focus_scores[c0 + k] = float(cv2.Laplacian(fk, cv2.CV_32F).var())

    if n < 2:
        ov0 = np.zeros((n, gh, gw), dtype=bool)
        return TimelineTensors(
            frames=frames, cell_score=np.zeros((1, gh, gw), dtype=np.float16),
            cell_max=np.zeros((1, gh, gw), dtype=np.uint8), cut_impulse=np.zeros(1, dtype=bool),
            motion_mask=np.zeros((n, gh, gw), dtype=bool), overlay_mask=ov0, blk_ptp=blk_ptp,
            sharp_share=sharp_share, hpp_comb=hpp_comb, scc_score=scc_score,
            blank_step=_blank_steps_outside_overlays(frames, blk_ptp, ov0),
            thresh=MIN_BT_THRESH, px_delta=MIN_PX_DELTA, tw=tw, th=th,
            caption_band_mask=np.zeros((gh, gw), dtype=bool), focus_scores=focus_scores,
            phase_dx=np.zeros(1, dtype=np.float32), phase_dy=np.zeros(1, dtype=np.float32),
            phase_conf=np.zeros(1, dtype=np.float32), fps=fps,
        )

    m_steps = n - 1
    k3 = np.ones((3, 3), np.uint8)
    cell_score = np.empty((m_steps, gh, gw), dtype=np.float16)
    cell_max = np.empty((m_steps, gh, gw), dtype=np.uint8)
    phase_dx = np.zeros(m_steps, dtype=np.float32)
    phase_dy = np.zeros(m_steps, dtype=np.float32)
    phase_conf = np.zeros(m_steps, dtype=np.float32)

    d_act = np.zeros((h8, w8), dtype=np.uint32)
    first_act = np.full((h8, w8), m_steps, dtype=np.int32)
    last_act = np.full((h8, w8), -1, dtype=np.int32)

    py0, py1 = int(0.16 * th), max(int(0.16 * th) + 16, int(0.94 * th))
    px0, px1 = int(0.06 * tw), max(int(0.06 * tw) + 16, int(0.94 * tw))
    can_phase = (py1 - py0 >= 16) and (px1 - px0 >= 32)
    hann_2d = cv2.createHanningWindow((256, 128), cv2.CV_32F) if can_phase else None

    for c0 in range(0, m_steps, _STREAM_CHUNK):
        c1 = min(m_steps, c0 + _STREAM_CHUNK)
        sub_f = frames[c0 : c1 + 1]
        chunk_len = c1 - c0

        # 1. Activity accumulators for Welch spectral widget seed mask
        raw_abs = cv2.absdiff(sub_f[1:, :h8, :w8], sub_f[:-1, :h8, :w8])
        chg = raw_abs > 12
        d_act += chg.sum(axis=0, dtype=np.uint32)
        any_c = chg.any(axis=0)
        if any_c.any():
            first_local = c0 + np.argmax(chg, axis=0)
            last_local = (c1 - 1) - np.argmax(chg[::-1], axis=0)
            first_act = np.where(any_c & (first_local < first_act), first_local, first_act)
            last_act = np.where(any_c & (last_local > last_act), last_local, last_act)

        # 2. Pure-uint8 SIMD Birchfield-Tomasi dissimilarity (zero int16/int64 upcasts)
        f_max = np.empty_like(sub_f)
        f_min = np.empty_like(sub_f)
        for k in range(chunk_len + 1):
            cv2.dilate(sub_f[k], k3, dst=f_max[k])
            cv2.erode(sub_f[k], k3, dst=f_min[k])

        diffs = np.empty((chunk_len, h8, w8), dtype=np.uint8)
        for k in range(chunk_len):
            a_u, b_u = sub_f[k, :h8, :w8], sub_f[k + 1, :h8, :w8]
            amx, amn = f_max[k, :h8, :w8], f_min[k, :h8, :w8]
            bmx, bmn = f_max[k + 1, :h8, :w8], f_min[k + 1, :h8, :w8]
            dab = cv2.max(cv2.subtract(b_u, amx), cv2.subtract(amn, b_u))
            dba = cv2.max(cv2.subtract(a_u, bmx), cv2.subtract(bmn, a_u))
            cv2.max(dab, dba, dst=diffs[k])

        cells = diffs.reshape(chunk_len, gh, 8, gw, 8).transpose(0, 1, 3, 2, 4).reshape(chunk_len, gh, gw, 64)
        top_k = min(4, cells.shape[-1])
        cell_score[c0:c1] = np.partition(cells, -top_k, axis=-1)[..., -top_k:].mean(axis=-1).astype(np.float16)
        cell_max[c0:c1] = cells.max(axis=-1)

        # 3. Subpixel FFT Phase Correlation for pan/scroll velocity tracking
        if can_phase and hann_2d is not None:
            prev_p = _phase_roi(sub_f[0], py0, py1, px0, px1)
            for k in range(chunk_len):
                cur_p = _phase_roi(sub_f[k + 1], py0, py1, px0, px1)
                if float(prev_p.std()) >= 3.0 and float(cur_p.std()) >= 3.0:
                    (dx, dy), resp = cv2.phaseCorrelate(prev_p, cur_p, hann_2d)
                    phase_dx[c0 + k] = float((dx / 256.0) * ((px1 - px0) / max(1, tw)))
                    phase_dy[c0 + k] = float((dy / 128.0) * ((py1 - py0) / max(1, th)))
                    phase_conf[c0 + k] = float(resp)
                prev_p = cur_p

    spectral_ov = _detect_spectral_widget_overlays(frames, blk_ptp, d_act, first_act, last_act, fps=fps)

    _, _, ov_init = _extract_temporal_masks(cell_score, MIN_BT_THRESH, n, gh, gw, spectral_overlay=spectral_ov, fps=fps)
    ov_any = cv2.dilate(ov_init.any(axis=0).astype(np.uint8), k3) > 0
    bg_mask = ~ov_any if int((~ov_any).sum()) >= max(1, int(0.40 * gh * gw)) else np.ones((gh, gw), dtype=bool)

    sample_step = max(1, m_steps // 1024)
    cs_sub = cell_score[::sample_step, bg_mask].astype(np.float32)
    cm_sub = cell_max[::sample_step, bg_mask].astype(np.float32)
    quiet_noise = min(float(np.percentile(np.percentile(cs_sub, 99.0, axis=1), 50)), 20.0)
    quiet_max_px = min(float(np.percentile(np.percentile(cm_sub, 99.8, axis=1), 50)), 36.0)

    kf_bt_noise = 0.0
    kf_px_noise = 0.0
    kf_rad = max(2, int(round(1.0 * fps)))
    if keyframe_pts is not None and len(keyframe_pts) >= 2:
        for t_kf in keyframe_pts:
            if 1.0 <= t_kf <= (n - 2) * step_s:
                center = int(round(t_kf * fps))
                for s_idx in range(max(0, center - kf_rad), min(m_steps, center + kf_rad)):
                    bg_top = float(cell_score[s_idx, bg_mask].max())
                    if 6.0 <= bg_top <= 30.0:
                        kf_bt_noise = max(kf_bt_noise, bg_top)
                        kf_px_noise = max(kf_px_noise, min(38.0, float(cell_max[s_idx, bg_mask].max())))

    thresh = max(MIN_BT_THRESH, quiet_noise * 1.6 + 11.0, kf_bt_noise * 1.15 + 1.5)
    px_delta = max(MIN_PX_DELTA, int(round(quiet_max_px * 1.8 + 16.0)), int(round(kf_px_noise * 1.25 + 6.0)))

    caption_band = _detect_burned_in_caption_or_status_bands(n, th, tw, cell_score, thresh, fps=fps)
    cut_impulse, motion_mask, overlay_mask = _extract_temporal_masks(
        cell_score, thresh, n, gh, gw, spectral_overlay=spectral_ov | caption_band, fps=fps,
    )
    blank_step = _blank_steps_outside_overlays(frames, blk_ptp, overlay_mask)
    if use_attention:
        frame_keys, attn_novelty, plateau_coherence = compute_timeline_self_attention(
            frames, overlay_mask, caption_band, blank_step, fps=fps, chunk_size=_STREAM_CHUNK
        )
    else:
        frame_keys = np.zeros((0, 64), dtype=np.float32)
        attn_novelty = np.zeros(0, dtype=np.float32)
        plateau_coherence = np.zeros(0, dtype=np.float32)

    return TimelineTensors(
        frames=frames, cell_score=cell_score, cell_max=cell_max, cut_impulse=cut_impulse,
        motion_mask=motion_mask, overlay_mask=overlay_mask, blk_ptp=blk_ptp, sharp_share=sharp_share,
        hpp_comb=hpp_comb, scc_score=scc_score, blank_step=blank_step, thresh=thresh, px_delta=px_delta,
        tw=tw, th=th, caption_band_mask=caption_band, focus_scores=focus_scores,
        phase_dx=phase_dx, phase_dy=phase_dy, phase_conf=phase_conf,
        frame_keys=frame_keys, attn_novelty=attn_novelty, plateau_coherence=plateau_coherence, fps=fps,
    )


def decode_regimes_viterbi(tt: TimelineTensors) -> list[tuple[int, int, str]]:
    """Decode timeline steps into `{blank, static, dynamic}` visual sections without chattering."""
    n, gh, gw = tt.motion_mask.shape
    if n <= max(2, int(round(2.0 * tt.fps))):
        return [(0, n, "blank" if bool(tt.blank_step.all()) else "static")]

    raw_is_dyn = np.zeros(n, dtype=bool)
    m_steps = tt.cell_score.shape[0]
    k3 = np.ones((3, 3), np.uint8)
    gate = np.float16(tt.thresh)
    has_attn = len(tt.attn_novelty) == n and len(tt.plateau_coherence) == n

    for t in range(n):
        if tt.blank_step[t]:
            continue
        ov_dil = cv2.dilate(tt.overlay_mask[t].astype(np.uint8), k3) > 0
        t_step = min(m_steps - 1, t)
        non_ov_step = (((tt.cell_score[t_step] >= gate) & (~ov_dil))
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
            raw_is_dyn[t] = True

    is_dyn = raw_is_dyn.copy()
    coherent_static_cutaway = np.zeros(n, dtype=bool)

    if has_attn:
        # 1a. 2D Subspace Geodesic Dissolve Bridge (`Fernando et al. 2000`):
        # A linear cross-dissolve `I(t) = (1 - a) I_L + a I_R` stays inside `span(k_L, k_R)` (`proj_energy >= 0.84`),
        # whereas 3D rotations, wipes, and camera pans displace edges into orthogonal spatial cells (`proj_energy < 0.70`).
        w_plat = max(3, int(round(2.0 * tt.fps)))
        max_dissolve_len = max(2, int(round(3.0 * tt.fps)))
        idx_d = 0
        while idx_d < n:
            if not raw_is_dyn[idx_d]:
                idx_d += 1
                continue
            end_d = idx_d + 1
            while end_d < n and raw_is_dyn[end_d]:
                end_d += 1
            if (end_d - idx_d) <= max_dissolve_len and idx_d >= w_plat and (end_d + w_plat) <= n:
                left_sl = slice(idx_d - w_plat, idx_d)
                right_sl = slice(end_d, end_d + w_plat)
                if (
                    not bool(raw_is_dyn[left_sl].any())
                    and not bool(raw_is_dyn[right_sl].any())
                    and not bool(tt.blank_step[left_sl].any())
                    and not bool(tt.blank_step[right_sl].any())
                    and float(tt.scc_score[left_sl].mean()) >= 0.52
                    and float(tt.scc_score[right_sl].mean()) >= 0.52
                    and float(tt.plateau_coherence[left_sl].mean()) >= 0.90
                    and float(tt.plateau_coherence[right_sl].mean()) >= 0.90
                    and float(tt.attn_novelty[idx_d : min(n, end_d + 1)].max()) >= 0.38
                ):
                    k_l = tt.frame_keys[left_sl].mean(axis=0)
                    nl = float(np.linalg.norm(k_l))
                    k_r = tt.frame_keys[right_sl].mean(axis=0)
                    nr = float(np.linalg.norm(k_r))
                    if nl > 1e-6 and nr > 1e-6:
                        u1 = k_l / nl
                        k_rn = k_r / nr
                        orth = k_rn - float(np.dot(k_rn, u1)) * u1
                        n_orth = float(np.linalg.norm(orth))
                        u2 = orth / n_orth if n_orth > 1e-6 else np.zeros_like(u1)
                        mid_k = tt.frame_keys[idx_d:end_d]
                        mid_norms = np.linalg.norm(mid_k, axis=-1)
                        if bool((mid_norms > 0.5).all()):
                            proj_energy = (mid_k @ u1) ** 2 + (mid_k @ u2) ** 2
                            if float(proj_energy.min()) >= 0.84:
                                is_dyn[idx_d:end_d] = False
            idx_d = end_d

        # 1b. Scene-Transition-Graph (STG) Cutaway Contrast (`Yeung & Yeo 1998`; `Sidiropoulos et al. 2011`):
        # Recover >= 4.0s coherent full-screen slide cutaways inside camera/stage talks (`min_cos <= 0.30`),
        # while ignoring pauses inside ongoing synthetic whiteboards (`l_scc & r_scc >= 0.88`) or same-shot pauses (`max_cos > 0.85`).
        min_cutaway_len = max(6, int(round(4.0 * tt.fps)))
        ctx_far = max(4, int(round(4.0 * tt.fps)))
        ctx_near = max(1, int(round(1.0 * tt.fps)))
        idx_s = 0
        while idx_s < n:
            if is_dyn[idx_s] or tt.blank_step[idx_s]:
                idx_s += 1
                continue
            end_s = idx_s + 1
            while end_s < n and not is_dyn[end_s] and not tt.blank_step[end_s]:
                end_s += 1
            if (end_s - idx_s) >= min_cutaway_len:
                core_sl = slice(idx_s + 1, max(idx_s + 2, end_s - 1))
                if (
                    float(tt.scc_score[idx_s:end_s].mean()) >= 0.72
                    and float(tt.plateau_coherence[core_sl].mean()) >= 0.90
                ):
                    k_in = tt.frame_keys[core_sl].mean(axis=0)
                    n_in = float(np.linalg.norm(k_in))
                    l_lo, l_hi = max(0, idx_s - ctx_far), max(0, idx_s - ctx_near)
                    r_lo, r_hi = min(n, end_s + ctx_near), min(n, end_s + ctx_far)
                    if n_in > 1e-6 and (l_hi - l_lo >= 2 or r_hi - r_lo >= 2):
                        k_in = k_in / n_in
                        cos_vals: list[float] = []
                        scc_vals: list[float] = []
                        if l_hi - l_lo >= 2:
                            lk = tt.frame_keys[l_lo:l_hi]
                            lv = np.linalg.norm(lk, axis=-1) > 0.5
                            if bool(lv.any()):
                                cos_vals.append(float((lk[lv] @ k_in).mean()))
                            scc_vals.append(float(tt.scc_score[l_lo:l_hi].mean()))
                        if r_hi - r_lo >= 2:
                            rk = tt.frame_keys[r_lo:r_hi]
                            rv = np.linalg.norm(rk, axis=-1) > 0.5
                            if bool(rv.any()):
                                cos_vals.append(float((rk[rv] @ k_in).mean()))
                            scc_vals.append(float(tt.scc_score[r_lo:r_hi].mean()))
                        both_synthetic = len(scc_vals) == 2 and min(scc_vals) >= 0.88
                        if (
                            cos_vals
                            and not both_synthetic
                            and min(cos_vals) <= 0.30
                            and max(cos_vals) <= 0.85
                        ):
                            coherent_static_cutaway[idx_s:end_s] = True
            idx_s = end_s

    cost_emit = np.empty((n, 3), dtype=np.float64)
    for t in range(n):
        if tt.blank_step[t]:
            cost_emit[t] = [0.0, 2.2, 2.6]
        elif is_dyn[t]:
            cost_emit[t] = [3.0, 1.25, 0.0]
        elif coherent_static_cutaway[t]:
            cost_emit[t] = [3.0, 0.0, 1.15]
        else:
            cost_emit[t] = [3.0, 0.0, 0.68]

    trans = np.array([[0.0, 1.8, 2.2], [1.8, 0.0, 4.4], [2.2, 4.4, 0.0]], dtype=np.float64) * (tt.fps / 2.0)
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
    gate = np.float16(tt.thresh)
    step_s = tt.step_s
    min_mov_cells = max(2, int(round(2 * (tt.tw * tt.th) / (640.0 * 360.0))))
    moving_step = np.zeros(m_steps, dtype=bool)
    for s in range(m_steps):
        if tt.blank_step[s] or tt.cut_impulse[s]:
            continue
        t_mid = (s + 0.5) * step_s
        if any(a - 0.25 <= t_mid <= b + 0.25 for a, b in speaker_intervals):
            continue
        ov_dil = cv2.dilate((tt.overlay_mask[s] | tt.caption_band_mask).astype(np.uint8), k3) > 0
        if int(((tt.cell_score[s] >= gate) & (~ov_dil)).sum()) >= min_mov_cells:
            moving_step[s] = True

    raw_moving = moving_step.copy()
    max_gap = max(1, int(round(0.5 * tt.fps)))
    for g in range(1, max_gap + 1):
        if m_steps >= g + 2:
            bridged = raw_moving[: -g - 1] & raw_moving[g + 1 :]
            for k in range(1, g + 1):
                moving_step[k : m_steps - g - 1 + k] |= bridged

    motion_s = 0.0
    i = 0
    while i < m_steps:
        if not moving_step[i]:
            i += 1
            continue
        j = i + 1
        while j < m_steps and moving_step[j]:
            j += 1
        run_s = (j - i) * step_s
        if run_s >= MOTION_RUN_S and int(raw_moving[i:j].sum()) >= 0.80 * (j - i):
            motion_s += run_s
        i = j
    return float(min(1.0, max(0.0, motion_s / duration_s)))
