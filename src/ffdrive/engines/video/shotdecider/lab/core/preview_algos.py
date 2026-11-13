"""Orthogonal pure-CV spatial hygiene & kinematic preview engine:
- Stratified `10 uniform + 10 peak` probe timestamp selector (eliminates human-area selection bias);
- Aspect-coupled rolling subtitle band detector (portrait y in [0.48, 0.88] vs landscape y in [0.74, 0.98]);
- Strict corner/margin full-span watermark filter (never touches diagram headers or IDE code);
- Morphological step-vs-gradient graphic structure score (excludes subtitle rows & per-frame letterbox bars);
- Phase-correlation coherent panning / conveyor-belt detector (`COHERENT_PANNING` mode).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import cv2
import numpy as np

from ffdrive.engines.video.shotdecider.lab.contracts.schemas import (
    OcrTextBox,
    SpatialHygieneMask,
    StratifiedProbeObservation,
    TemporalMotionMode,
    VisualPreviewSummary,
    VisualWindowTelemetry,
)

_NORM_TEXT_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_LEXICON_CLEAN_RE = re.compile(r"^[\W_]+|[\W_]+$", re.UNICODE)
_PURE_DIGITS_RE = re.compile(r"^\d+$")
_KERNEL_3X3 = np.ones((3, 3), dtype=np.uint8)


def _norm_ocr_str(text: str) -> str:
    return _NORM_TEXT_RE.sub("", text.lower())


def _char_dice_similarity(a: str, b: str) -> float:
    sa, sb = _norm_ocr_str(a), _norm_ocr_str(b)
    if not sa or not sb:
        return 0.0
    if sa == sb:
        return 1.0
    if len(sa) == 1 or len(sb) == 1:
        return 1.0 if sa in sb or sb in sa else 0.0
    bg_a = {sa[i : i + 2] for i in range(len(sa) - 1)}
    bg_b = {sb[i : i + 2] for i in range(len(sb) - 1)}
    return 2.0 * len(bg_a & bg_b) / float(len(bg_a) + len(bg_b))


def _trim_per_frame_letterbox(gray: np.ndarray) -> tuple[int, int, int, int]:
    """Find per-frame active content bounds `(x0, y0, x1, y1)` by stripping dark/flat letterbox bars
    ONLY when the middle canvas is substantially brighter than the outer bars (protects dark slides/IDEs).
    """
    h, w = gray.shape[:2]
    if h < 32 or w < 32:
        return 0, 0, w, h

    is_portrait = h > w * 1.05
    max_y = int(h * (0.32 if is_portrait else 0.14))
    max_x = int(w * (0.14 if is_portrait else 0.22))

    mid_patch = gray[int(h * 0.32) : int(h * 0.68), int(w * 0.25) : int(w * 0.75)]
    mid_mean = float(mid_patch.mean()) if mid_patch.size else 64.0

    y0 = 0
    while y0 < max_y:
        row = gray[y0, :]
        if float(row.std()) < 4.5 and float(row.mean()) < 28.0 and (mid_mean - float(row.mean())) > 18.0:
            y0 += 1
        else:
            break

    y1 = h
    while (h - y1) < max_y and y1 > y0 + 24:
        row = gray[y1 - 1, :]
        if float(row.std()) < 4.5 and float(row.mean()) < 28.0 and (mid_mean - float(row.mean())) > 18.0:
            y1 -= 1
        else:
            break

    x0 = 0
    while x0 < max_x:
        col = gray[y0:y1, x0]
        if float(col.std()) < 4.5 and float(col.mean()) < 28.0 and (mid_mean - float(col.mean())) > 18.0:
            x0 += 1
        else:
            break

    x1 = w
    while (w - x1) < max_x and x1 > x0 + 24:
        col = gray[y0:y1, x1 - 1]
        if float(col.std()) < 4.5 and float(col.mean()) < 28.0 and (mid_mean - float(col.mean())) > 18.0:
            x1 -= 1
        else:
            break

    return x0, y0, x1, y1


def compute_graphic_structure_score(
    bgr_frame: np.ndarray,
    *,
    canvas_norm: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0),
    exclude_y_band_norm: tuple[float, float] | None = None,
) -> float:
    """Morphological step-vs-shading score in [0.0, 1.0].
    Rendered slides, diagrams, charts, and dark-mode IDEs jump directly from flat digital fill
    (`local_range <= 5`) to sharp foreground step-edges (`local_range > 38`).
    Camera footage, blurry retro ads, spotlights, and MVs are dominated by continuous mid-gradients (`6..28`).
    """
    fh, fw = bgr_frame.shape[:2]
    cx0 = min(fw - 16, max(0, int(round(canvas_norm[0] * fw))))
    cy0 = min(fh - 16, max(0, int(round(canvas_norm[1] * fh))))
    cx1 = max(cx0 + 16, min(fw, int(round(canvas_norm[2] * fw))))
    cy1 = max(cy0 + 16, min(fh, int(round(canvas_norm[3] * fh))))

    roi_bgr = bgr_frame[cy0:cy1, cx0:cx1]
    gray_full = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY)

    # Strip per-frame dynamic letterbox bars (e.g. horizontal clips embedded in vertical shorts)
    lx0, ly0, lx1, ly1 = _trim_per_frame_letterbox(gray_full)
    gray = gray_full[ly0:ly1, lx0:lx1]
    rh, rw = gray.shape[:2]
    if rh < 24 or rw < 24:
        return 0.0

    # Build valid-row boolean mask to exclude subtitle band WITHOUT painting artificial edges
    valid_rows = np.ones(rh, dtype=bool)
    if exclude_y_band_norm is not None:
        sub_y0 = int(round(max(0.0, exclude_y_band_norm[0] - 0.02) * fh)) - (cy0 + ly0)
        sub_y1 = int(round(min(1.0, exclude_y_band_norm[1] + 0.02) * fh)) - (cy0 + ly0)
        s0, s1 = max(0, sub_y0), min(rh, sub_y1)
        if s1 > s0 and (rh - (s1 - s0)) >= 16:
            valid_rows[s0:s1] = False

    local_range = cv2.dilate(gray, _KERNEL_3X3) - cv2.erode(gray, _KERNEL_3X3)
    lr_valid = local_range[valid_rows, :]
    gray_valid = gray[valid_rows, :]

    smooth_grad_frac = float(((lr_valid > 5) & (lr_valid <= 28)).mean())
    sharp_step_frac = float((lr_valid > 38).mean())

    non_black_flat = float(((lr_valid <= 5) & (gray_valid >= 18)).mean())
    black_flat = float(((lr_valid <= 5) & (gray_valid < 18)).mean())
    dark_slide_validity = min(1.0, sharp_step_frac / 0.014) * float(
        np.clip(1.0 - smooth_grad_frac / 0.22, 0.0, 1.0)
    )
    effective_flat = non_black_flat + black_flat * dark_slide_validity
    flat_score = float(np.clip((effective_flat - 0.24) / 0.46, 0.0, 1.0))

    step_dominance = sharp_step_frac / (sharp_step_frac + 0.55 * smooth_grad_frac + 1e-5)
    crisp_score = float(np.clip((step_dominance - 0.18) / 0.35, 0.0, 1.0))
    density_gate = float(np.clip((sharp_step_frac - 0.006) / 0.018, 0.0, 1.0))
    if density_gate <= 1e-4 or flat_score <= 1e-4:
        return 0.0

    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))[valid_rows, :]
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))[valid_rows, :]
    mag = gx + gy
    strong = mag > 62.0
    if float(strong.mean()) < 0.004:
        return 0.0

    ortho = (np.minimum(gx[strong], gy[strong]) / (np.maximum(gx[strong], gy[strong]) + 1e-5)) < 0.22
    ortho_score = float(np.clip((float(ortho.mean()) - 0.24) / 0.38, 0.0, 1.0))
    geom_score = 0.65 * crisp_score + 0.35 * ortho_score

    return round(float(np.clip(flat_score * density_gate * geom_score, 0.0, 1.0)), 4)


class VisualStreamAccumulator:
    """Two-pass spatial hygiene & kinematic analyzer over a 2.0fps stream + stratified AI probes."""

    def __init__(
        self,
        *,
        native_width: int,
        native_height: int,
        duration_s: float,
        window_s: float = 15.0,
    ) -> None:
        self._native_w = max(1, native_width)
        self._native_h = max(1, native_height)
        self._duration_s = max(0.1, duration_s)
        self._window_s = window_s

        self._frame_count = 0
        self._welford_mean: np.ndarray | None = None
        self._welford_m2: np.ndarray | None = None
        self._edge_acc: np.ndarray | None = None

        self._times: list[float] = []
        self._mini_frames: list[np.ndarray] = []
        self._max_buffered = 2400

    def update(self, time_s: float, frame_bgr: np.ndarray) -> None:
        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        gray_f = gray.astype(np.float32)

        self._frame_count += 1
        if self._welford_mean is None or self._welford_mean.shape != gray_f.shape:
            self._welford_mean = gray_f.copy()
            self._welford_m2 = np.zeros_like(gray_f)
            self._edge_acc = np.zeros(gray.shape, dtype=np.uint32)
        else:
            delta = gray_f - self._welford_mean
            self._welford_mean += delta / float(self._frame_count)
            delta2 = gray_f - self._welford_mean
            self._welford_m2 += delta * delta2

        edges = cv2.Canny(gray, 60, 150) > 0
        self._edge_acc += edges.astype(np.uint32)

        h, w = frame_bgr.shape[:2]
        short = min(h, w)
        if short > 160:
            sc = 160.0 / float(short)
            mini = cv2.resize(
                frame_bgr,
                (max(16, int(round(w * sc))), max(16, int(round(h * sc)))),
                interpolation=cv2.INTER_AREA,
            )
        else:
            mini = frame_bgr.copy()

        self._times.append(time_s)
        self._mini_frames.append(mini)

        if len(self._mini_frames) > self._max_buffered:
            self._times = self._times[::2]
            self._mini_frames = self._mini_frames[::2]

    def _detect_active_canvas_norm(self) -> tuple[float, float, float, float]:
        if self._welford_m2 is None or self._frame_count < 6:
            return (0.0, 0.0, 1.0, 1.0)

        t_std = np.sqrt(self._welford_m2 / float(max(1, self._frame_count - 1)))
        h, w = t_std.shape
        globally_frozen = float((t_std < 3.2).mean()) > 0.88
        mean_luma = self._welford_mean if self._welford_mean is not None else np.full_like(t_std, 128.0)

        def is_dead_strip(std_slice: np.ndarray, luma_slice: np.ndarray) -> bool:
            frozen_frac = float((std_slice < 3.5).mean())
            if globally_frozen:
                return frozen_frac >= 0.96 and float(luma_slice.mean()) < 24.0
            return frozen_frac >= 0.94

        max_y_trim = int(h * 0.36)
        max_x_trim = int(w * 0.36)

        y0 = 0
        while y0 < max_y_trim and is_dead_strip(t_std[y0, :], mean_luma[y0, :]):
            y0 += 1

        y1 = h
        while (h - y1) < max_y_trim and y1 > y0 + 16 and is_dead_strip(t_std[y1 - 1, :], mean_luma[y1 - 1, :]):
            y1 -= 1

        x0 = 0
        while x0 < max_x_trim and is_dead_strip(t_std[y0:y1, x0], mean_luma[y0:y1, x0]):
            x0 += 1

        x1 = w
        while (w - x1) < max_x_trim and x1 > x0 + 16 and is_dead_strip(t_std[y0:y1, x1 - 1], mean_luma[y0:y1, x1 - 1]):
            x1 -= 1

        nx0 = round(x0 / w, 4) if (x0 / w) >= 0.02 else 0.0
        ny0 = round(y0 / h, 4) if (y0 / h) >= 0.02 else 0.0
        nx1 = round(x1 / w, 4) if (1.0 - x1 / w) >= 0.02 else 1.0
        ny1 = round(y1 / h, 4) if (1.0 - y1 / h) >= 0.02 else 1.0

        if (nx1 - nx0) * (ny1 - ny0) < 0.25:
            return (0.0, 0.0, 1.0, 1.0)
        return (nx0, ny0, nx1, ny1)

    def select_stratified_probe_timestamps(
        self,
        *,
        n_uniform: int = 10,
        n_peaks: int = 10,
    ) -> list[tuple[float, bool]]:
        """Select `(timestamp_s, is_uniform)`:
        - `n_uniform` unbiased evenly spaced probes for human-area & caption-flicker statistics;
        - `n_peaks` stillness + graphic-structure peak probes to catch fleeting slides/charts.
        """
        if not self._times:
            return []

        canvas = self._detect_active_canvas_norm()
        total = len(self._times)
        if total <= n_uniform + 2:
            return [(t, True) for t in self._times]

        # 1. Uniform baseline stratum
        u_count = min(n_uniform, max(4, int(round(self._duration_s / 4.5))))
        u_indices = np.linspace(0, total - 1, num=u_count, dtype=int)
        chosen: dict[float, bool] = {round(self._times[int(i)], 3): True for i in u_indices}

        # 2. Preliminary peak scores across buffered stream
        prelim_scores = np.zeros(total, dtype=np.float32)
        prev_g: np.ndarray | None = None
        for idx, bgr in enumerate(self._mini_frames):
            g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            still_bonus = 0.0
            if prev_g is not None and prev_g.shape == g.shape:
                changed = float((np.abs(g.astype(np.int16) - prev_g.astype(np.int16)) > 20).mean())
                still_bonus = 1.0 if changed < 0.01 else 0.0
            prev_g = g
            # Subsample graphic check every 2nd frame for fast selection
            if idx % 2 == 0 or idx == total - 1:
                g_score = compute_graphic_structure_score(bgr, canvas_norm=canvas)
            else:
                g_score = float(prelim_scores[idx - 1])
            prelim_scores[idx] = 0.45 * still_bonus + 0.55 * g_score

        # Divide timeline into `n_peaks` buckets and pick best peak not colliding with uniform probes
        p_count = min(n_peaks, max(2, int(round(self._duration_s / 6.0))))
        times_arr = np.asarray(self._times, dtype=np.float32)
        bucket_len = self._duration_s / float(p_count)

        for b in range(p_count):
            t0 = b * bucket_len
            t1 = (b + 1) * bucket_len if b < p_count - 1 else self._duration_s + 0.01
            cand_idxs = np.where((times_arr >= t0) & (times_arr < t1))[0]
            if cand_idxs.size == 0:
                continue
            ranked = cand_idxs[np.argsort(-prelim_scores[cand_idxs])]
            for r_idx in ranked:
                ts_cand = round(float(times_arr[int(r_idx)]), 3)
                if all(abs(ts_cand - existing_t) >= 1.2 for existing_t in chosen):
                    chosen[ts_cand] = False
                    break

        return sorted(chosen.items(), key=lambda kv: kv[0])

    def _detect_persistent_ui_box(
        self,
        active_canvas: tuple[float, float, float, float],
    ) -> tuple[float, tuple[float, float, float, float] | None]:
        if self._edge_acc is None or self._frame_count < 6:
            return 0.0, None

        persistence_map = self._edge_acc.astype(np.float32) / float(self._frame_count)
        h, w = persistence_map.shape
        nx0, ny0, nx1, ny1 = active_canvas

        x_lo = min(w - 4, int(round(nx0 * w)) + max(3, int(w * 0.025)))
        x_hi = max(x_lo + 4, int(round(nx1 * w)) - max(3, int(w * 0.025)))
        y_lo = min(h - 4, int(round(ny0 * h)) + max(3, int(h * 0.025)))
        y_hi = max(y_lo + 4, int(round(ny1 * h)) - max(3, int(h * 0.025)))

        inner = persistence_map[y_lo:y_hi, x_lo:x_hi]
        if inner.size < 64:
            return 0.0, None

        row_strength = inner.mean(axis=1)
        col_strength = inner.mean(axis=0)
        h_lines = np.where(row_strength > 0.52)[0] + y_lo
        v_lines = np.where(col_strength > 0.52)[0] + x_lo

        best_score = float(np.clip(max(float(row_strength.max()), float(col_strength.max())), 0.0, 1.0))

        by0 = int(h_lines[0]) if h_lines.size and h_lines[0] < h * 0.30 else int(round(ny0 * h))
        by1 = int(h_lines[-1]) if h_lines.size and h_lines[-1] > h * 0.68 else int(round(ny1 * h))
        bx0 = int(v_lines[0]) if v_lines.size and v_lines[0] < w * 0.32 else int(round(nx0 * w))
        bx1 = int(v_lines[-1]) if v_lines.size and v_lines[-1] > w * 0.68 else int(round(nx1 * w))

        active_area = max(1.0, (nx1 - nx0) * (ny1 - ny0) * w * h)
        box_area_frac = ((bx1 - bx0) * (by1 - by0)) / active_area

        if best_score >= 0.58 and 0.35 <= box_area_frac <= 0.94:
            norm_box = (round(bx0 / w, 4), round(by0 / h, 4), round(bx1 / w, 4), round(by1 / h, 4))
            return round(best_score, 4), norm_box

        return round(best_score * 0.55, 4), None

    def _parse_spatio_temporal_ocr(
        self,
        probes: Sequence[StratifiedProbeObservation],
        active_canvas: tuple[float, float, float, float],
    ) -> tuple[
        float,
        float,
        tuple[float, float] | None,
        tuple[tuple[float, float, float, float], ...],
        tuple[str, ...],
        dict[float, tuple[float, tuple[str, ...]]],
    ]:
        """Separate OCR boxes into:
        1. Strict Corner/Margin Full-Span Watermarks (>=75% hit rate + spans early/mid/late + small border box);
        2. Aspect-Coupled Rolling Caption Band (portrait [0.48, 0.88] vs landscape [0.74, 0.98]);
        3. Salient Slide/Code/Catalog Content + On-Screen Lexicon.
        """
        n_probes = len(probes)
        if n_probes == 0:
            return 0.0, 0.0, None, (), (), {}

        nx0, ny0, nx1, ny1 = active_canvas
        aspect = self._native_w / float(self._native_h)
        is_portrait = aspect < 0.95

        valid_per_probe: list[list[OcrTextBox]] = [
            [b for b in p.ocr_boxes if b.confidence >= 0.58 and len(_norm_ocr_str(b.text)) >= 1]
            for p in probes
        ]

        # Pass 1: Strict Corner / Margin Full-Span Watermarks (protects diagram headers & IDE code!)
        watermark_indices: set[tuple[int, int]] = set()
        clusters: list[list[tuple[int, int, float, OcrTextBox]]] = []

        for p_idx, (p, boxes) in enumerate(zip(probes, valid_per_probe)):
            for b_idx, box in enumerate(boxes):
                x0, y0, x1, y1 = box.norm_box
                cx, cy, bh = 0.5 * (x0 + x1), 0.5 * (y0 + y1), y1 - y0
                placed = False
                for cluster in clusters:
                    _, _, _, ref = cluster[0]
                    rx0, ry0, rx1, ry1 = ref.norm_box
                    if (
                        abs(cy - 0.5 * (ry0 + ry1)) <= 0.035
                        and abs(cx - 0.5 * (rx0 + rx1)) <= 0.065
                        and abs(bh - (ry1 - ry0)) <= 0.025
                        and _char_dice_similarity(box.text, ref.text) >= 0.72
                    ):
                        cluster.append((p_idx, b_idx, p.time_s, box))
                        placed = True
                        break
                if not placed:
                    clusters.append([(p_idx, b_idx, p.time_s, box)])

        min_wm_hits = max(4, int(np.ceil(n_probes * 0.75)))
        watermark_rects: list[tuple[float, float, float, float]] = []

        for cluster in clusters:
            distinct_probes = {it[0] for it in cluster}
            times_hit = [it[2] for it in cluster]
            _, _, _, ref_b = cluster[0]
            bx0, by0, bx1, by1 = ref_b.norm_box
            bcx, bcy = 0.5 * (bx0 + bx1), 0.5 * (by0 + by1)
            box_area = max(0.0, (bx1 - bx0) * (by1 - by0))

            outside_active = (bcy < ny0 - 0.01) or (bcy > ny1 + 0.01) or (bcx < nx0 - 0.01) or (bcx > nx1 + 0.01)
            near_border = (bcy <= ny0 + 0.14) or (bcy >= ny1 - 0.14) or (bcx <= nx0 + 0.18) or (bcx >= nx1 - 0.18)
            spans_full_video = (
                self._duration_s >= 20.0
                and min(times_hit) <= self._duration_s * 0.28
                and max(times_hit) >= self._duration_s * 0.72
            )

            is_true_wm = (
                (outside_active and len(distinct_probes) >= 3)
                or (
                    len(distinct_probes) >= min_wm_hits
                    and spans_full_video
                    and near_border
                    and box_area <= 0.045
                )
            )
            if is_true_wm:
                for p_i, b_i, _, _ in cluster:
                    watermark_indices.add((p_i, b_i))
                watermark_rects.append((
                    round(float(np.median([it[3].norm_box[0] for it in cluster])), 4),
                    round(float(np.median([it[3].norm_box[1] for it in cluster])), 4),
                    round(float(np.median([it[3].norm_box[2] for it in cluster])), 4),
                    round(float(np.median([it[3].norm_box[3] for it in cluster])), 4),
                ))

        # Pass 2: Aspect-Coupled Rolling Spoken Caption Band
        # Portrait shorts place captions at y in [0.48, 0.88]; Landscape videos strictly at bottom y in [0.74, 0.98]
        y_zone_lo, y_zone_hi = (0.48, 0.88) if is_portrait else (0.74, 0.98)
        caption_cands: list[tuple[int, int, float, OcrTextBox]] = []

        for p_idx, boxes in enumerate(valid_per_probe):
            non_wm_count = sum(1 for bi in range(len(boxes)) if (p_idx, bi) not in watermark_indices)
            for b_idx, box in enumerate(boxes):
                if (p_idx, b_idx) in watermark_indices:
                    continue
                x0, y0, x1, y1 = box.norm_box
                cx, cy, bh = 0.5 * (x0 + x1), 0.5 * (y0 + y1), y1 - y0
                if y_zone_lo <= cy <= y_zone_hi and 0.22 <= cx <= 0.78 and bh <= 0.13 and non_wm_count <= 7:
                    caption_cands.append((p_idx, b_idx, cy, box))

        best_flicker = 0.0
        best_band: tuple[float, float] | None = None
        rolling_caption_indices: set[tuple[int, int]] = set()
        min_cap_probes = max(3, int(np.ceil(n_probes * 0.25)))

        if n_probes >= 5 and caption_cands:
            for band_c in np.linspace(y_zone_lo + 0.04, y_zone_hi - 0.04, 12):
                in_band = [it for it in caption_cands if abs(it[2] - band_c) <= 0.06]
                by_probe: dict[int, list[str]] = {}
                for p_i, _, _, bx in in_band:
                    by_probe.setdefault(p_i, []).append(_norm_ocr_str(bx.text))

                if len(by_probe) < min_cap_probes:
                    continue
                joined = [" ".join(v) for v in by_probe.values() if "".join(v)]
                if len(joined) < min_cap_probes:
                    continue

                unique_rate = len(set(joined)) / float(len(joined))
                if unique_rate < 0.55:
                    continue

                presence_rate = len(by_probe) / float(n_probes)
                flicker = presence_rate * float(np.clip((unique_rate - 0.35) / 0.55, 0.0, 1.0))
                if flicker > best_flicker:
                    best_flicker = flicker
                    y_lo = max(y_zone_lo - 0.02, float(np.percentile([it[3].norm_box[1] for it in in_band], 10)) - 0.02)
                    y_hi = min(1.00, float(np.percentile([it[3].norm_box[3] for it in in_band], 90)) + 0.02)
                    best_band = (round(y_lo, 4), round(y_hi, 4))

        if best_flicker >= 0.26 and best_band is not None:
            blo, bhi = best_band
            for p_i, b_i, cy, _ in caption_cands:
                if blo - 0.015 <= cy <= bhi + 0.015:
                    rolling_caption_indices.add((p_i, b_i))
        else:
            best_flicker = round(best_flicker, 4)
            best_band = None

        # Pass 3: Genuine Content Text Salience + On-Screen Lexicon
        lexicon_counts: dict[str, float] = {}
        lexicon_display: dict[str, str] = {}
        probe_readout: dict[float, tuple[float, tuple[str, ...]]] = {}
        salience_vals: list[float] = []

        for p_idx, p in enumerate(probes):
            chars = 0
            area = 0.0
            p_terms: list[str] = []

            for b_idx, box in enumerate(valid_per_probe[p_idx]):
                if (p_idx, b_idx) in watermark_indices or (p_idx, b_idx) in rolling_caption_indices:
                    continue
                x0, y0, x1, y1 = box.norm_box
                cy = 0.5 * (y0 + y1)
                if cy < ny0 - 0.01 or cy > ny1 + 0.01:
                    continue

                clean_txt = _LEXICON_CLEAN_RE.sub("", box.text.strip())
                if not clean_txt:
                    continue
                chars += len(clean_txt)
                area += max(0.0, (x1 - x0) * (y1 - y0))

                if box.confidence >= 0.66 and 2 <= len(clean_txt) <= 34 and not _PURE_DIGITS_RE.match(clean_txt):
                    key = clean_txt.lower()
                    lexicon_counts[key] = lexicon_counts.get(key, 0.0) + box.confidence
                    # Prefer casing with capital letters (e.g. 'Kubernetes', 'iPhone', 'KubeProxy')
                    if key not in lexicon_display or sum(c.isupper() for c in clean_txt) > sum(
                        c.isupper() for c in lexicon_display[key]
                    ):
                        lexicon_display[key] = clean_txt
                    if lexicon_display[key] not in p_terms:
                        p_terms.append(lexicon_display[key])

            sal = round(max(min(1.0, chars / 95.0), 0.85 * min(1.0, area / 0.13)), 4)
            probe_readout[p.time_s] = (sal, tuple(p_terms[:8]))
            salience_vals.append(sal)

        if salience_vals:
            arr = np.asarray(salience_vals, dtype=np.float32)
            slide_text_salience = float(0.55 * arr.mean() + 0.45 * np.percentile(arr, 75))
        else:
            slide_text_salience = 0.0

        ranked_keys = sorted(lexicon_counts, key=lambda k: lexicon_counts[k], reverse=True)[:40]
        global_lexicon = tuple(lexicon_display[k] for k in ranked_keys)

        return (
            round(float(np.clip(slide_text_salience, 0.0, 1.0)), 4),
            round(float(np.clip(best_flicker, 0.0, 1.0)), 4),
            best_band,
            tuple(watermark_rects),
            global_lexicon,
            probe_readout,
        )

    def _classify_motion_mode(
        self,
        *,
        stillness: float,
        panning: float,
        cuts_pm: float,
        graphic: float,
        text_sal: float,
        carrier_win_ratio: float,
    ) -> TemporalMotionMode:
        if panning >= 0.24 and stillness < 0.35:
            return TemporalMotionMode.COHERENT_PANNING
        if stillness >= 0.30 and cuts_pm < 3.8:
            return TemporalMotionMode.STATIC_DOMINANT
        if stillness >= 0.08 and (graphic >= 0.18 or text_sal >= 0.20 or carrier_win_ratio >= 0.20):
            return TemporalMotionMode.INTERMITTENT_SWITCH
        return TemporalMotionMode.CONTINUOUS_ACTION

    def finalize(self, probes: Sequence[StratifiedProbeObservation]) -> VisualPreviewSummary:
        active_canvas = self._detect_active_canvas_norm()
        nx0, ny0, nx1, ny1 = active_canvas
        active_area = round((nx1 - nx0) * (ny1 - ny0), 4)
        ui_persist, persistent_box = self._detect_persistent_ui_box(active_canvas)

        (
            slide_text_salience,
            sub_flicker,
            sub_band_norm,
            watermark_rects,
            global_lexicon,
            probe_readout,
        ) = self._parse_spatio_temporal_ocr(probes, active_canvas)

        # Post-OCR Exact Stream Pass: exclude subtitle band & per-frame letterbox bars!
        eval_box = persistent_box if (persistent_box is not None and ui_persist >= 0.60) else active_canvas

        pair_times: list[float] = []
        pair_static: list[bool] = []
        pair_cut: list[bool] = []
        pair_shift_vec: list[tuple[float, float, float]] = []  # (dx_norm, dy_norm, resp)
        frame_graphics: list[float] = []

        prev_gray: np.ndarray | None = None
        prev_hist: np.ndarray | None = None
        prev_edges: np.ndarray | None = None
        prev_small_f: np.ndarray | None = None
        hann_win: np.ndarray | None = None

        for ts, mini_bgr in zip(self._times, self._mini_frames):
            fh, fw = mini_bgr.shape[:2]
            cx0 = min(fw - 12, max(0, int(round(eval_box[0] * fw))))
            cy0 = min(fh - 12, max(0, int(round(eval_box[1] * fh))))
            cx1 = max(cx0 + 12, min(fw, int(round(eval_box[2] * fw))))
            cy1 = max(cy0 + 12, min(fh, int(round(eval_box[3] * fh))))

            roi_full = mini_bgr[cy0:cy1, cx0:cx1]
            g_full = cv2.cvtColor(roi_full, cv2.COLOR_BGR2GRAY)
            lx0, ly0, lx1, ly1 = _trim_per_frame_letterbox(g_full)
            roi_bgr = roi_full[ly0:ly1, lx0:lx1]
            roi_gray = g_full[ly0:ly1, lx0:lx1]
            rh, rw = roi_gray.shape[:2]

            valid_rows = np.ones(rh, dtype=bool)
            if sub_band_norm is not None:
                s0 = max(0, int(round((sub_band_norm[0] - 0.02) * fh)) - (cy0 + ly0))
                s1 = min(rh, int(round((sub_band_norm[1] + 0.02) * fh)) - (cy0 + ly0))
                if s1 > s0 and (rh - (s1 - s0)) >= 12:
                    valid_rows[s0:s1] = False

            hsv = cv2.cvtColor(roi_bgr[valid_rows, :, :], cv2.COLOR_BGR2HSV)
            hist = cv2.calcHist([hsv], [0, 1], None, [16, 16], [0, 180, 0, 256])
            cv2.normalize(hist, hist)
            edges = cv2.Canny(roi_gray, 55, 145)[valid_rows, :] > 0

            # Resize masked gray to fixed (144, 88) for shape-consistent stillness, cut, and phase-correlation
            norm_gray = cv2.resize(roi_gray[valid_rows, :], (144, 88), interpolation=cv2.INTER_AREA)
            norm_edges = cv2.resize(edges.astype(np.uint8), (144, 88), interpolation=cv2.INTER_NEAREST) > 0
            norm_f = norm_gray.astype(np.float32)

            if hann_win is None:
                hann_win = cv2.createHanningWindow((144, 88), cv2.CV_32F)

            is_static = False
            is_cut = False
            dx_n, dy_n, p_resp = 0.0, 0.0, 0.0

            if prev_gray is not None:
                diff = np.abs(norm_gray.astype(np.int16) - prev_gray.astype(np.int16))
                changed_frac = float((diff > 20).mean())
                is_static = changed_frac < 0.009

                if not is_static:
                    hist_corr = float(cv2.compareHist(prev_hist, hist, cv2.HISTCMP_CORREL))
                    dil_prev = cv2.dilate(prev_edges.astype(np.uint8), _KERNEL_3X3) > 0
                    e_sum = int(norm_edges.sum()) + int(prev_edges.sum())
                    e_recall = float((norm_edges & dil_prev).sum() * 2) / float(e_sum) if e_sum >= 30 else 0.0

                    is_cut = (
                        changed_frac > 0.25
                        and e_recall < 0.34
                        and (hist_corr < 0.62 or float(diff.mean()) > 36.0)
                    )

                    if not is_cut and prev_small_f is not None:
                        (dx, dy), resp = cv2.phaseCorrelate(prev_small_f, norm_f, hann_win)
                        dx_n, dy_n, p_resp = dx / 144.0, dy / 88.0, float(resp)

                pair_times.append(ts)
                pair_static.append(is_static)
                pair_cut.append(is_cut)
                pair_shift_vec.append((dx_n, dy_n, p_resp))

            # Reuse previous graphic score on identical static frames for speed
            if is_static and frame_graphics:
                frame_graphics.append(frame_graphics[-1])
            else:
                frame_graphics.append(
                    compute_graphic_structure_score(
                        mini_bgr,
                        canvas_norm=eval_box,
                        exclude_y_band_norm=sub_band_norm,
                    )
                )

            prev_gray = norm_gray
            prev_hist = hist
            prev_edges = norm_edges
            prev_small_f = norm_f

        # Identify coherent panning pairs (translation >= 1.4% of canvas, high phase response, consistent sign)
        n_pairs = len(pair_times)
        pair_panning = [False] * n_pairs
        pan_speeds: list[float] = []

        for i in range(n_pairs):
            dx_n, dy_n, resp = pair_shift_vec[i]
            mag = float(np.hypot(dx_n, dy_n))
            if resp < 0.38 or mag < 0.014 or mag > 0.45 or pair_cut[i] or pair_static[i]:
                continue
            # Check directional consistency with adjacent pair
            consistent = False
            for nb in (i - 1, i + 1):
                if 0 <= nb < n_pairs:
                    ndx, ndy, nresp = pair_shift_vec[nb]
                    if nresp >= 0.32 and (dx_n * ndx + dy_n * ndy) > 0.00015:
                        consistent = True
                        break
            if consistent:
                pair_panning[i] = True
                dt = max(0.2, (pair_times[i] - pair_times[i - 1]) if i > 0 else 0.5)
                pan_speeds.append((mag / dt) * 60.0)

        still_ratio = float(np.mean(pair_static)) if pair_static else 0.0
        pan_ratio = float(np.mean(pair_panning)) if pair_panning else 0.0
        pan_spm = float(np.median(pan_speeds)) if pan_speeds else 0.0
        cuts_pm = float(np.sum(pair_cut)) / max(self._duration_s / 60.0, 1e-3)
        graphic_mean = float(np.mean(frame_graphics)) if frame_graphics else 0.0

        # Unbiased human area statistics strictly from uniform baseline probes
        uniform_humans = [p.human_area_ratio for p in probes if p.is_uniform]
        if len(uniform_humans) < 3:
            uniform_humans = [p.human_area_ratio for p in probes]
        h_mean = float(np.mean(uniform_humans)) if uniform_humans else 0.0
        h_std = float(np.std(uniform_humans)) if uniform_humans else 0.0

        # Build 15s local visual windows
        n_win = max(1, int(np.ceil(self._duration_s / self._window_s)))
        pt_arr = np.asarray(pair_times, dtype=np.float32)
        ps_arr = np.asarray(pair_static, dtype=bool)
        pp_arr = np.asarray(pair_panning, dtype=bool)
        pc_arr = np.asarray(pair_cut, dtype=bool)
        ft_arr = np.asarray(self._times, dtype=np.float32)
        fg_arr = np.asarray(frame_graphics, dtype=np.float32)

        windows: list[VisualWindowTelemetry] = []
        for idx in range(n_win):
            t0 = round(idx * self._window_s, 3)
            t1 = round(min(self._duration_s, (idx + 1) * self._window_s), 3)
            if t1 <= t0:
                continue
            dur_m = max((t1 - t0) / 60.0, 1e-3)
            pm = (pt_arr >= t0) & (pt_arr < t1)
            fm = (ft_arr >= t0) & (ft_arr < t1)

            w_still = float(ps_arr[pm].mean()) if pm.any() else 0.0
            w_pan = float(pp_arr[pm].mean()) if pm.any() else 0.0
            w_cuts = float(pc_arr[pm].sum()) / dur_m if pm.any() else 0.0
            w_graph = float(fg_arr[fm].mean()) if fm.any() else 0.0

            near_probes = [
                probe_readout[p.time_s]
                for p in probes
                if (t0 - 3.0) <= p.time_s <= (t1 + 3.0) and p.time_s in probe_readout
            ]
            if near_probes:
                raw_sal = max(item[0] for item in near_probes)
                # Suppress fleeting poster/billboard text on chaotic zero-stillness, non-panning B-roll
                if w_still < 0.04 and w_pan < 0.15 and w_graph < 0.16:
                    raw_sal *= 0.35
                w_txt = round(raw_sal, 4)
                w_terms: list[str] = []
                for _, tms in near_probes:
                    for tm in tms:
                        if tm not in w_terms:
                            w_terms.append(tm)
            else:
                w_txt = round(slide_text_salience * (0.4 if w_graph < 0.15 else 1.0), 4)
                w_terms = []

            has_carrier = (w_graph >= 0.20) or (w_txt >= 0.18)
            w_mode = self._classify_motion_mode(
                stillness=w_still,
                panning=w_pan,
                cuts_pm=w_cuts,
                graphic=w_graph,
                text_sal=w_txt,
                carrier_win_ratio=1.0 if has_carrier else 0.0,
            )
            windows.append(
                VisualWindowTelemetry(
                    start_s=t0,
                    end_s=t1,
                    motion_mode=w_mode,
                    stillness_ratio=round(w_still, 4),
                    panning_ratio=round(w_pan, 4),
                    cuts_per_min=round(w_cuts, 2),
                    graphic_score=round(w_graph, 4),
                    text_salience=w_txt,
                    has_visual_carrier=has_carrier,
                    on_screen_terms=tuple(w_terms[:6]),
                )
            )

        carrier_ratio = float(np.mean([w.has_visual_carrier for w in windows])) if windows else 0.0
        global_mode = self._classify_motion_mode(
            stillness=still_ratio,
            panning=pan_ratio,
            cuts_pm=cuts_pm,
            graphic=graphic_mean,
            text_sal=slide_text_salience,
            carrier_win_ratio=carrier_ratio,
        )

        lock_slide = persistent_box is not None and ui_persist >= 0.62 and still_ratio >= 0.35
        hygiene = SpatialHygieneMask(
            active_canvas_norm=active_canvas,
            active_canvas_area_ratio=active_area,
            lock_slide_box=lock_slide,
            locked_slide_box_norm=persistent_box if lock_slide else None,
            ui_box_persistence=ui_persist,
            mask_subtitle_band=sub_band_norm is not None,
            subtitle_band_y_norm=sub_band_norm,
            subtitle_flicker_score=sub_flicker,
            corner_watermarks_norm=watermark_rects,
        )

        self._mini_frames.clear()
        n_uni = sum(1 for p in probes if p.is_uniform)

        return VisualPreviewSummary(
            sampled_stream_frames=self._frame_count,
            uniform_probes=n_uni,
            peak_probes=len(probes) - n_uni,
            aspect_ratio=round(self._native_w / float(self._native_h), 4),
            stillness_ratio=round(still_ratio, 4),
            coherent_panning_ratio=round(pan_ratio, 4),
            panning_screens_per_min=round(pan_spm, 2),
            cuts_per_minute=round(cuts_pm, 2),
            graphic_structure_score=round(graphic_mean, 4),
            slide_text_salience=slide_text_salience,
            visual_carrier_window_ratio=round(carrier_ratio, 4),
            human_area_mean=round(h_mean, 4),
            human_area_std=round(h_std, 4),
            motion_mode=global_mode,
            hygiene=hygiene,
            on_screen_lexicon=global_lexicon,
            windows=tuple(windows),
        )