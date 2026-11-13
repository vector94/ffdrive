"""Slide-area localization per layout section, dark-theme-safe border trimming, and visual similarity helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import cv2
import imagehash
import numpy as np
from PIL import Image

from ffdrive.engines.video.sections.timeline import TimelineTensors

BLANK_SHARE = 0.999
BLANK_TOLERANCE = 16
BORDER_DARK = 16
DARK_CANVAS_MEDIAN = 28.0
PURE_BLACK_BAR = 8
BORDER_MIN_AREA = 0.25

PIXEL_DELTA = 28
LIVE_MIN_POINTS = 3
LIVE_WIDEN = 8
JOIN_DISTANCE = 10
MIN_GROUP_SHARE = 0.05
SLIDE_PROPORTIONS = (1.15, 2.05)
FRAMED_PROPORTIONS = (1.18, 1.92)
CANONICAL_ASPECTS = (4.0 / 3.0, 16.0 / 10.0, 16.0 / 9.0)
MIN_FRAME_SHARE = 0.15
BORDER_PERSISTS = 0.85
BORDER_COVERED = 0.7
MIN_CONTENT_SHARE = 0.25
EDGE_LOW, EDGE_HIGH = 18, 52
SCENE_CHANGE = 0.5
MIN_SLIDE_SHARE = 0.001
BG_TOLERANCE = 18
BG_SHARE = 0.80


@dataclass(frozen=True)
class SectionArea:
    box: tuple[int, int, int, int]  # (x0, y0, x1, y1)
    how: Literal["framed", "groups", "whole picture"]
    share: float | None = None


def is_blank(image_bgr: np.ndarray) -> bool:
    """Whether a picture is a blank or waiting screen with almost every pixel near its median."""
    if image_bgr is None or image_bgr.size == 0:
        return True
    grey = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY) if image_bgr.ndim == 3 else image_bgr
    near_median = np.abs(grey.astype(np.int16) - int(np.median(grey))) <= BLANK_TOLERANCE
    return bool(near_median.mean() >= BLANK_SHARE)


def remove_black_borders_with_box(image_bgr: np.ndarray) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    """Strip outer black letterbox/pillarbox bars without slicing dark-theme slides or terminals.
    Returns `(cropped_bgr, (x0, y0, x1, y1))`."""
    if image_bgr is None or image_bgr.size == 0:
        return image_bgr, (0, 0, 0, 0)
    h, w = image_bgr.shape[:2]
    grey = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY) if image_bgr.ndim == 3 else image_bgr
    cy0, cy1 = h // 6, max(h // 6 + 1, h - h // 6)
    cx0, cx1 = w // 6, max(w // 6 + 1, w - w // 6)
    interior_med = float(np.median(grey[cy0:cy1, cx0:cx1]))

    if interior_med > DARK_CANVAS_MEDIAN:
        rows = np.flatnonzero(grey.max(axis=1) > BORDER_DARK)
        cols = np.flatnonzero(grey.max(axis=0) > BORDER_DARK)
        if rows.size == 0 or cols.size == 0:
            return image_bgr, (0, 0, w, h)
        y0, y1, x0, x1 = int(rows[0]), int(rows[-1]) + 1, int(cols[0]), int(cols[-1]) + 1
    else:
        if interior_med < PURE_BLACK_BAR + 8:
            return image_bgr, (0, 0, w, h)
        rows = np.flatnonzero((grey.max(axis=1) > PURE_BLACK_BAR) | (grey.std(axis=1) > 3.0))
        cols = np.flatnonzero((grey.max(axis=0) > PURE_BLACK_BAR) | (grey.std(axis=0) > 3.0))
        if rows.size == 0 or cols.size == 0:
            return image_bgr, (0, 0, w, h)
        top, bot = int(rows[0]), h - (int(rows[-1]) + 1)
        left, right = int(cols[0]), w - (int(cols[-1]) + 1)
        y0, y1 = (top, h - bot) if min(top, bot) >= 4 and abs(top - bot) <= max(12, h // 12) else (0, h)
        x0, x1 = (left, w - right) if min(left, right) >= 4 and abs(left - right) <= max(12, w // 12) else (0, w)

    if (y1 - y0) * (x1 - x0) < BORDER_MIN_AREA * grey.size:
        return image_bgr, (0, 0, w, h)
    return image_bgr[y0:y1, x0:x1], (x0, y0, x1, y1)


def remove_black_borders(image_bgr: np.ndarray) -> np.ndarray:
    return remove_black_borders_with_box(image_bgr)[0]


def prepare_slide_crop(raw_crop: np.ndarray,
                       crop_non_stat: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray | None]:
    """Trim outer black bars once and mask active overlays/captions on the OCR copy only."""
    clean, (rx0, ry0, rx1, ry1) = remove_black_borders_with_box(raw_crop)
    if crop_non_stat is None or crop_non_stat.shape != raw_crop.shape[:2] or not crop_non_stat.any():
        return clean, clean, None
    trimmed_non_stat = crop_non_stat[ry0:ry1, rx0:rx1]
    if not trimmed_non_stat.any():
        return clean, clean, None
    static_mask = ~trimmed_non_stat
    clean_ocr = clean.copy()
    bg_fill = (np.median(clean_ocr[static_mask], axis=0).astype(np.uint8)
               if static_mask.any() else np.median(clean_ocr, axis=(0, 1)).astype(np.uint8))
    clean_ocr[trimmed_non_stat] = bg_fill
    return clean, clean_ocr, static_mask


def phash_int(image_bgr: np.ndarray) -> int:
    """64-bit perceptual DCT hash of a BGR picture."""
    rgb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)
    return int(str(imagehash.phash(Image.fromarray(rgb))), 16)


def hamming_dist(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def compute_ssim(a_bgr: np.ndarray, b_bgr: np.ndarray, width: int = 320,
                 valid_mask: np.ndarray | None = None) -> float:
    """Windowed Structural Similarity Index, optionally restricted to `valid_mask`."""
    if a_bgr is None or b_bgr is None or a_bgr.size == 0 or b_bgr.size == 0:
        return 0.0
    h = max(32, int(round(a_bgr.shape[0] * width / max(1, a_bgr.shape[1]))))
    ga = cv2.resize(cv2.cvtColor(a_bgr, cv2.COLOR_BGR2GRAY) if a_bgr.ndim == 3 else a_bgr,
                    (width, h), interpolation=cv2.INTER_AREA).astype(np.float32)
    gb = cv2.resize(cv2.cvtColor(b_bgr, cv2.COLOR_BGR2GRAY) if b_bgr.ndim == 3 else b_bgr,
                    (width, h), interpolation=cv2.INTER_AREA).astype(np.float32)

    c1, c2 = (0.01 * 255.0) ** 2, (0.03 * 255.0) ** 2
    mu1 = cv2.GaussianBlur(ga, (11, 11), 1.5)
    mu2 = cv2.GaussianBlur(gb, (11, 11), 1.5)
    mu1_sq, mu2_sq, mu1_mu2 = mu1 * mu1, mu2 * mu2, mu1 * mu2
    sigma1_sq = cv2.GaussianBlur(ga * ga, (11, 11), 1.5) - mu1_sq
    sigma2_sq = cv2.GaussianBlur(gb * gb, (11, 11), 1.5) - mu2_sq
    sigma12 = cv2.GaussianBlur(ga * gb, (11, 11), 1.5) - mu1_mu2

    denom = np.maximum((mu1_sq + mu2_sq + c1) * (sigma1_sq + sigma2_sq + c2), 1e-6)
    s_map = ((2.0 * mu1_mu2 + c1) * (2.0 * sigma12 + c2)) / denom
    if valid_mask is not None:
        m_small = cv2.resize(valid_mask.astype(np.uint8), (width, h), interpolation=cv2.INTER_NEAREST) > 0
        if int(m_small.sum()) >= 64:
            return float(np.mean(s_map[m_small]))
    return float(np.mean(s_map))


def focus_sharpness(gray: np.ndarray) -> float:
    """Laplacian variance focus sharpness measure."""
    if gray is None or gray.size == 0:
        return 0.0
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def monotonic_edge_inclusion(earlier_bgr: np.ndarray, later_bgr: np.ndarray,
                             valid_mask: np.ndarray | None = None) -> tuple[bool, float]:
    """Whether earlier strokes persist inside a richer later frame (a build step or live-ink addition)."""
    if earlier_bgr is None or later_bgr is None or earlier_bgr.size == 0 or later_bgr.size == 0:
        return False, 0.0
    h, w = earlier_bgr.shape[:2]
    if later_bgr.shape[:2] != (h, w):
        later_bgr = cv2.resize(later_bgr, (w, h), interpolation=cv2.INTER_AREA)
    ga = cv2.cvtColor(earlier_bgr, cv2.COLOR_BGR2GRAY) if earlier_bgr.ndim == 3 else earlier_bgr
    gb = cv2.cvtColor(later_bgr, cv2.COLOR_BGR2GRAY) if later_bgr.ndim == 3 else later_bgr
    ea = cv2.Canny(ga, 35, 105) > 0
    eb = cv2.Canny(gb, 35, 105) > 0
    if valid_mask is not None:
        m_bool = cv2.resize(valid_mask.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0
        ea &= m_bool
        eb &= m_bool
    n_ea, n_eb = int(ea.sum()), int(eb.sum())
    if n_ea < 80:
        return False, 0.0
    eb_dil = cv2.dilate(eb.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    containment = float((ea & eb_dil).sum() / n_ea)
    return (containment >= 0.89 and n_eb > n_ea * 1.03), containment


def split_static_by_structural_edges(frames, blank_step: np.ndarray,
                                     f0: int, f1: int, *, fps: float = 2.0) -> list[tuple[int, int]]:
    """Split a static section at the exact transition step where outer meeting or window chrome switches layout."""
    n_len = f1 - f0
    if n_len < max(8, int(round(12.0 * fps))):
        return [(f0, f1)]
    nb = ~blank_step[f0:f1]
    small = np.empty((n_len, 18, 32), dtype=np.float32)
    for c0 in range(0, n_len, 128):
        c1 = min(n_len, c0 + 128)
        chunk = frames[f0 + c0 : f0 + c1]
        for k in range(c1 - c0):
            small[c0 + k] = cv2.resize(chunk[k], (32, 18), interpolation=cv2.INTER_AREA)
    sm_mask = np.zeros((18, 32), dtype=bool)
    sm_mask[:3, :] = sm_mask[-3:, :] = sm_mask[:, :4] = sm_mask[:, -4:] = True

    win = max(4, int(round(5.0 * fps)))
    min_nb = max(3, int(round(3.5 * fps)))
    min_sep = max(4, int(round(6.0 * fps)))
    scores = np.zeros(n_len, dtype=np.float32)
    for t in range(win, n_len - win):
        if int(nb[t - win : t].sum()) >= min_nb and int(nb[t : t + win].sum()) >= min_nb:
            before = small[t - win : t][nb[t - win : t]][:, sm_mask]
            after = small[t : t + win][nb[t : t + win]][:, sm_mask]
            vb = np.median(before, axis=0)
            va = np.median(after, axis=0)
            diff_vec = np.abs(vb - va)
            step = max(float(np.mean(diff_vec)), 0.65 * float(np.percentile(diff_vec, 88)))
            if step > 38.0:
                spread = 0.5 * (float(np.mean(np.abs(before - vb))) + float(np.mean(np.abs(after - va))))
                if step - spread > 12.0:
                    scores[t] = step - spread

    cuts = [0]
    for t in range(win, n_len - win):
        if scores[t] <= 0.0 or t - cuts[-1] < min_sep:
            continue
        lo, hi = max(win, t - win), min(n_len - win, t + win + 1)
        if scores[t] >= float(scores[lo:hi].max()):
            cuts.append(t)
    cuts.append(n_len)
    return [(f0 + cuts[k], f0 + cuts[k + 1]) for k in range(len(cuts) - 1)]


def _color_canny(img: np.ndarray, low: int = EDGE_LOW, high: int = EDGE_HIGH) -> np.ndarray:
    """Multi-channel max Canny edge map so isoluminant color headers/borders are never missed."""
    if img.ndim == 2:
        return cv2.Canny(img, low, high)
    e0 = cv2.Canny(img[:, :, 0], low, high)
    e1 = cv2.Canny(img[:, :, 1], low, high)
    e2 = cv2.Canny(img[:, :, 2], low, high)
    return np.maximum(np.maximum(e0, e1), e2)


def _aspect_err(ar: float) -> float:
    return min(abs(ar - c) / c for c in CANONICAL_ASPECTS)


def _max_ch_diff(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    d = cv2.absdiff(a, b)
    return d if d.ndim == 2 else np.max(d, axis=2)


def _trim_dilation_halo(
    med_bgr: np.ndarray,
    sync_slide: np.ndarray,
    box: tuple[int, int, int, int],
) -> tuple[int, int, int, int]:
    """Inset up to 2px of outer Canny-dilation halo when the 1px rim sits on static exterior chrome."""
    x0, y0, x1, y1 = box
    h, w = med_bgr.shape[:2]
    if x1 - x0 < 24 or y1 - y0 < 24:
        return x0, y0, x1, y1

    def _line_is_exterior(line_px: np.ndarray, ext_strip: np.ndarray, inr_strip: np.ndarray, axis: int) -> bool:
        if line_px.shape[0] < 8 or ext_strip.size == 0 or inr_strip.size == 0:
            return False
        ext_med = np.median(ext_strip, axis=axis).astype(np.uint8)
        inr_med = np.median(inr_strip, axis=axis).astype(np.uint8)
        if float(np.median(_max_ch_diff(inr_med, ext_med))) < 20.0:
            return False
        d_ext = _max_ch_diff(line_px, ext_med)
        d_inr = _max_ch_diff(line_px, inr_med)
        return float(((d_ext <= 18) & (d_ext + 8 < d_inr)).mean()) >= 0.70

    for _ in range(3):
        if 3 <= x0 < x1 - 12 and int(sync_slide[y0:y1, x0].sum()) == 0:
            if _line_is_exterior(
                med_bgr[y0 + 2 : y1 - 2, x0],
                med_bgr[y0 + 2 : y1 - 2, max(0, x0 - 3) : x0],
                med_bgr[y0 + 2 : y1 - 2, x0 + 2 : min(w, x0 + 5)],
                axis=1,
            ):
                x0 += 1
        if x0 + 12 < x1 <= w - 3 and int(sync_slide[y0:y1, x1 - 1].sum()) == 0:
            if _line_is_exterior(
                med_bgr[y0 + 2 : y1 - 2, x1 - 1],
                med_bgr[y0 + 2 : y1 - 2, x1 : min(w, x1 + 3)],
                med_bgr[y0 + 2 : y1 - 2, max(0, x1 - 5) : x1 - 2],
                axis=1,
            ):
                x1 -= 1
        if 3 <= y0 < y1 - 12 and int(sync_slide[y0, x0:x1].sum()) == 0:
            if _line_is_exterior(
                med_bgr[y0, x0 + 2 : x1 - 2],
                med_bgr[max(0, y0 - 3) : y0, x0 + 2 : x1 - 2],
                med_bgr[y0 + 2 : min(h, y0 + 5), x0 + 2 : x1 - 2],
                axis=0,
            ):
                y0 += 1
        if y0 + 12 < y1 <= h - 3 and int(sync_slide[y1 - 1, x0:x1].sum()) == 0:
            if _line_is_exterior(
                med_bgr[y1 - 1, x0 + 2 : x1 - 2],
                med_bgr[y1 : min(h, y1 + 3), x0 + 2 : x1 - 2],
                med_bgr[max(0, y1 - 5) : y1 - 2, x0 + 2 : x1 - 2],
                axis=0,
            ):
                y1 -= 1
    return x0, y0, x1, y1


def _framed_slide(pictures: list[np.ndarray], steady_pairs: list[int],
                  live: np.ndarray, sync_slide: np.ndarray,
                  sx: float = 1.0, sy: float = 1.0) -> tuple[tuple[int, int, int, int], float | None] | None:
    """Find a slide rectangle framed by persistent color/luma borders without cutting off slide headers."""
    h, w = pictures[0].shape[:2]
    widen = np.ones((3, 3), np.uint8)
    edges = [cv2.dilate(_color_canny(p), widen) > 0 for p in pictures]
    content = np.zeros((h, w), np.int32)
    for n in steady_pairs:
        content += edges[n] ^ edges[n + 1]
    content[live] = 0
    total = int(content.sum())

    seen = np.zeros((h, w), np.int32)
    pad_val = 0 if pictures[0].ndim == 2 else (0, 0, 0)
    for picture in pictures:
        framed = cv2.copyMakeBorder(picture, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=pad_val)
        seen += cv2.dilate(_color_canny(framed), widen)[1:-1, 1:-1] > 0
    border = (seen >= BORDER_PERSISTS * len(pictures)).astype(np.uint8)

    if total > 0:
        contours, _ = cv2.findContours(border, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        cands: list[tuple[int, tuple[int, int, int, int], float]] = []
        for x, y, cw, ch in {cv2.boundingRect(c) for c in contours}:
            ar = (cw * sx) / max(1.0, ch * sy)
            if cw * ch < MIN_FRAME_SHARE * w * h or not FRAMED_PROPORTIONS[0] <= ar <= FRAMED_PROPORTIONS[1]:
                continue
            if float(live[y : y + ch, x : x + cw].mean()) >= 0.35:
                continue
            edge = np.concatenate([border[y, x : x + cw], border[y + ch - 1, x : x + cw],
                                   border[y : y + ch, x], border[y : y + ch, x + cw - 1]])
            inside = int(content[y : y + ch, x : x + cw].sum())
            if edge.mean() < BORDER_COVERED or inside < MIN_CONTENT_SHARE * total:
                continue
            cands.append((cw * ch, (x, y, x + cw, y + ch), inside / total))

        if cands:
            filtered: list[tuple[int, tuple[int, int, int, int], float]] = []
            for area_a, (ax0, ay0, ax1, ay1), sh_a in cands:
                ar_a = ((ax1 - ax0) * sx) / max(1.0, (ay1 - ay0) * sy)
                drop = False
                for area_b, (bx0, by0, bx1, by1), _ in cands:
                    if area_b <= area_a * 1.03:
                        continue
                    if not (bx0 <= ax0 + 3 and by0 <= ay0 + 3 and bx1 >= ax1 - 3 and by1 >= ay1 - 3):
                        continue
                    if float(live[by0:by1, bx0:bx1].mean()) >= 0.15:
                        continue
                    ar_b = ((bx1 - bx0) * sx) / max(1.0, (by1 - by0) * sy)
                    same_w = abs(ax0 - bx0) <= 5 and abs(ax1 - bx1) <= 5
                    same_h = abs(ay0 - by0) <= 5 and abs(ay1 - by1) <= 5
                    is_full_b = area_b >= 0.96 * w * h
                    if same_w and (not is_full_b or int(sync_slide[by0:ay0, bx0:bx1].sum() + sync_slide[ay1:by1, bx0:bx1].sum()) >= 8):
                        drop = True
                        break
                    if same_h and not is_full_b and _aspect_err(ar_b) + 0.01 < _aspect_err(ar_a):
                        # Only merge horizontally if no dead workspace moat separates A from B\A
                        left_gap = bx1 - bx0 if ax0 - bx0 < 8 else int(sync_slide[by0:by1, max(bx0, ax0 - 8):ax0].sum())
                        right_gap = bx1 - bx0 if bx1 - ax1 < 8 else int(sync_slide[by0:by1, ax1:min(bx1, ax1 + 8)].sum())
                        if (ax0 - bx0 >= 8 and left_gap > 0) or (bx1 - ax1 >= 8 and right_gap > 0):
                            drop = True
                            break
                if not drop:
                    filtered.append((area_a, (ax0, ay0, ax1, ay1), sh_a))
            chosen_pool = filtered if filtered else cands
            best = min(chosen_pool, key=lambda item: item[0])
            x0, y0, x1, y1 = best[1]
            return (0 if x0 <= 2 else x0, 0 if y0 <= 2 else y0, w if x1 >= w - 2 else x1, h if y1 >= h - 2 else y1), best[2]

    # Single-slide or dark-theme framed window fallback: closed persistent border with clear inside/outside contrast
    closed = cv2.morphologyEx(border * 255, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(closed, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    med_img = np.median(np.stack(pictures[:20]), axis=0).astype(np.float32)
    best_static: tuple[float, tuple[int, int, int, int]] | None = None
    pad = 6
    for c in contours:
        area = cv2.contourArea(c)
        if not (0.22 * w * h <= area <= 0.93 * w * h):
            continue
        x, y, cw, ch = cv2.boundingRect(c)
        if not (0.24 * w * h <= cw * ch <= 0.93 * w * h) or area / max(1, cw * ch) < 0.88:
            continue
        ar = (cw * sx) / max(1.0, ch * sy)
        if not (FRAMED_PROPORTIONS[0] <= ar <= FRAMED_PROPORTIONS[1]):
            continue
        if float(live[y : y + ch, x : x + cw].mean()) >= 0.35:
            continue
        inside_s, outside_s = [], []
        if y >= pad:
            outside_s.append(med_img[y - pad : y, x : x + cw].reshape(-1, med_img.shape[-1] if med_img.ndim == 3 else 1))
            inside_s.append(med_img[y : y + pad, x : x + cw].reshape(-1, med_img.shape[-1] if med_img.ndim == 3 else 1))
        if h - (bh := y + ch) >= pad:
            outside_s.append(med_img[bh : bh + pad, x : x + cw].reshape(-1, med_img.shape[-1] if med_img.ndim == 3 else 1))
            inside_s.append(med_img[bh - pad : bh, x : x + cw].reshape(-1, med_img.shape[-1] if med_img.ndim == 3 else 1))
        if x >= pad:
            outside_s.append(med_img[y : y + ch, x - pad : x].reshape(-1, med_img.shape[-1] if med_img.ndim == 3 else 1))
            inside_s.append(med_img[y : y + ch, x : x + pad].reshape(-1, med_img.shape[-1] if med_img.ndim == 3 else 1))
        if w - (x + cw) >= pad:
            outside_s.append(med_img[y : y + ch, x + cw : x + cw + pad].reshape(-1, med_img.shape[-1] if med_img.ndim == 3 else 1))
            inside_s.append(med_img[y : y + ch, x + cw - pad : x + cw].reshape(-1, med_img.shape[-1] if med_img.ndim == 3 else 1))
        if len(outside_s) >= 2:
            in_med = np.median(np.vstack(inside_s), axis=0)
            out_med = np.median(np.vstack(outside_s), axis=0)
            contrast = float(np.max(np.abs(in_med - out_med)))
            if contrast >= 22.0:
                score = (cw * ch) * contrast
                if best_static is None or score > best_static[0]:
                    best_static = (score, (x, y, x + cw, y + ch))
    if best_static is not None:
        return best_static[1], None
    return None


def _slide_groups_box(slide: np.ndarray, join_dist: int = JOIN_DISTANCE, px_scale: float = 1.0) -> tuple[int, int, int, int]:
    joined = cv2.dilate(slide.astype(np.uint8), np.ones((2 * join_dist + 1,) * 2, np.uint8))
    count, labels = cv2.connectedComponents(joined)
    sizes = np.bincount(labels[slide], minlength=count)
    sizes[0] = 0
    main_lbl = int(sizes.argmax())
    ys_m, xs_m = np.nonzero(slide & (labels == main_lbl))
    mx0, my0, mx1, my1 = int(xs_m.min()), int(ys_m.min()), int(xs_m.max()) + 1, int(ys_m.max()) + 1

    keep = sizes >= MIN_GROUP_SHARE * sizes.max()
    min_cluster_px = max(8, int(round(16 * px_scale * px_scale)))
    tol_x = max(10, int(round(20 * px_scale)))
    tol_y = max(8, int(round(16 * px_scale)))
    tol_gap = max(16, int(round(32 * px_scale)))
    # Also retain smaller synchronized title/footer/edge text clusters aligned with the main slide span
    for k in range(1, count):
        if keep[k] or sizes[k] < min_cluster_px:
            continue
        yk, xk = np.nonzero(slide & (labels == k))
        kx0, ky0, kx1, ky1 = int(xk.min()), int(yk.min()), int(xk.max()) + 1, int(yk.max()) + 1
        x_aligned = kx0 >= mx0 - tol_x and kx1 <= mx1 + tol_x
        y_aligned = ky0 >= my0 - tol_y and ky1 <= my1 + tol_y and min(abs(kx0 - mx1), abs(mx0 - kx1)) <= tol_gap
        if x_aligned or y_aligned:
            keep[k] = True

    ys, xs = np.nonzero(slide & keep[labels])
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def _grow_over_background(med_bgr: np.ndarray, live: np.ndarray,
                          box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = box
    h, w = med_bgr.shape[:2]
    inside = med_bgr[y0:y1, x0:x1][~live[y0:y1, x0:x1]]
    if inside.size == 0:
        return x0, y0, x1, y1
    if med_bgr.ndim == 2:
        bg = int(np.bincount(inside.ravel(), minlength=256).argmax())
        looks_like_bg = (np.abs(med_bgr.astype(np.int16) - bg) <= BG_TOLERANCE) | live
    else:
        q = (inside // 8).astype(np.int32)
        keys = q[:, 0] * 1024 + q[:, 1] * 32 + q[:, 2]
        top_key = int(np.bincount(keys).argmax())
        mask_mode = keys == top_key
        bg_vec = np.median(inside[mask_mode], axis=0).astype(np.int16)
        looks_like_bg = (np.max(np.abs(med_bgr.astype(np.int16) - bg_vec), axis=2) <= BG_TOLERANCE) | live

    def ok(line: np.ndarray) -> bool:
        return line.size > 0 and float(line.mean()) >= BG_SHARE

    grown = True
    while grown:
        grown = False
        while x0 > 0 and ok(looks_like_bg[y0:y1, x0 - 1]):
            x0 -= 1
            grown = True
        while x1 < w and ok(looks_like_bg[y0:y1, x1]):
            x1 += 1
            grown = True
        while y0 > 0 and ok(looks_like_bg[y0 - 1, x0:x1]):
            y0 -= 1
            grown = True
        while y1 < h and ok(looks_like_bg[y1, x0:x1]):
            y1 += 1
            grown = True
    return x0, y0, x1, y1


def _refine_slide_box_outward(
    med_bgr: np.ndarray,
    sync_slide: np.ndarray,
    live: np.ndarray,
    box: tuple[int, int, int, int],
    sx: float,
    sy: float,
) -> tuple[int, int, int, int]:
    """Grow a candidate slide box across co-changing edge strips and snap clipped sides to canonical slide shapes."""
    x0, y0, x1, y1 = box
    h, w = sync_slide.shape
    if x0 <= 2 and y0 <= 2 and x1 >= w - 2 and y1 >= h - 2:
        return 0, 0, w, h

    # 1. Grow outward while any strip within 3px outside changes synchronously with the slide (no dead workspace moat)
    clean_sync = sync_slide & ~live
    progressed = True
    while progressed:
        progressed = False
        if x1 < w:
            hi = min(w, x1 + 3)
            if int(clean_sync[y0:y1, x1:hi].sum()) >= 3 and float(live[y0:y1, x1].mean()) < 0.10:
                x1 += 1
                progressed = True
        if x0 > 0:
            lo = max(0, x0 - 3)
            if int(clean_sync[y0:y1, lo:x0].sum()) >= 3 and float(live[y0:y1, x0 - 1].mean()) < 0.10:
                x0 -= 1
                progressed = True
        if y0 > 0:
            lo = max(0, y0 - 3)
            if int(clean_sync[lo:y0, x0:x1].sum()) >= 3 and float(live[y0 - 1, x0:x1].mean()) < 0.10:
                y0 -= 1
                progressed = True
        if y1 < h:
            hi = min(h, y1 + 3)
            if int(clean_sync[y1:hi, x0:x1].sum()) >= 3 and float(live[y1, x0:x1].mean()) < 0.10:
                y1 += 1
                progressed = True

    # 2. Check canonical slide aspect ratios (4:3, 16:10, 16:9) when one side was clipped by a low-contrast swoosh/banner
    med16 = med_bgr.astype(np.int16)
    ow, oh = (x1 - x0) * sx, (y1 - y0) * sy
    ar = ow / max(1.0, oh)

    def v_step(col: int) -> float:
        if col <= 1 or col >= w:
            return 0.0
        d = np.abs(med16[y0:y1, col] - med16[y0:y1, col - 2])
        vals = d if d.ndim == 1 else np.max(d, axis=1)
        return float(np.percentile(vals, 75)) if vals.size else 0.0

    def h_step(row: int) -> float:
        if row <= 1 or row >= h:
            return 0.0
        d = np.abs(med16[row, x0:x1] - med16[row - 2, x0:x1])
        vals = d if d.ndim == 1 else np.max(d, axis=1)
        return float(np.percentile(vals, 75)) if vals.size else 0.0

    # 2a. Width slightly too narrow for a canonical aspect (e.g., curved template swoosh on right/left edge)
    for target_ar in CANONICAL_ASPECTS:
        rel_short = (target_ar - ar) / target_ar
        if 0.006 <= rel_short <= 0.10:
            need_dx = int(round((target_ar * oh / sx) - (x1 - x0)))
            if 1 <= need_dx <= int(0.09 * w):
                best_rx, best_rs = None, 0.0
                for cx in range(max(x1 + 1, x1 + need_dx - 5), min(w, x1 + need_dx + 6)):
                    if float(live[y0:y1, x1:cx].mean()) >= 0.05:
                        continue
                    st = v_step(cx)
                    quiet_outside = cx >= w - 2 or int(clean_sync[y0:y1, cx : min(w, cx + 4)].sum()) <= 2
                    if st >= 8.0 and quiet_outside and st > best_rs:
                        best_rs, best_rx = st, cx
                if best_rx is not None and best_rs >= v_step(x1) * 0.65:
                    x1 = best_rx
                    ow = (x1 - x0) * sx
                    ar = ow / max(1.0, oh)
                    break

    # 2b. Height slightly too short for a canonical aspect (e.g., isoluminant colored header/footer bar)
    for target_ar in CANONICAL_ASPECTS:
        rel_wide = (ar - target_ar) / target_ar
        if 0.02 <= rel_wide <= 0.24:
            need_dy = int(round((ow / target_ar / sy) - (y1 - y0)))
            if 3 <= need_dy <= int(0.20 * h):
                for cy in range(max(0, y0 - need_dy - 5), min(y0, y0 - need_dy + 6)):
                    if cy >= y0 or float(live[cy:y0, x0:x1].mean()) >= 0.05:
                        continue
                    top_ok = cy <= 2 or h_step(cy) >= 12.0
                    li = med_bgr[cy:y0, min(w - 2, x0 + 1) : min(w, x0 + 4)]
                    lo_s = med_bgr[cy:y0, max(0, x0 - 4) : max(1, x0 - 1)]
                    ri = med_bgr[cy:y0, max(0, x1 - 4) : max(1, x1 - 1)]
                    ro_s = med_bgr[cy:y0, min(w - 2, x1 + 1) : min(w, x1 + 4)]
                    l_ok = x0 <= 3 or (li.shape == lo_s.shape and float(np.median(_max_ch_diff(li, lo_s))) >= 12.0)
                    r_ok = x1 >= w - 3 or (ri.shape == ro_s.shape and float(np.median(_max_ch_diff(ri, ro_s))) >= 12.0)
                    if top_ok and l_ok and r_ok:
                        y0 = cy
                        oh = (y1 - y0) * sy
                        ar = ow / max(1.0, oh)
                        break
    return x0, y0, x1, y1


def locate_section_area(tt: TimelineTensors, orig_w: int, orig_h: int, sf0: int, sf1: int,
                        non_static_cells: np.ndarray | None = None) -> SectionArea:
    """Locate the slide area inside `[sf0, sf1)` directly from in-memory 640px timeline frames."""
    orig_w, orig_h = max(1, orig_w), max(1, orig_h)
    n_total = len(tt.frames)
    lo = max(0, min(n_total - 1, sf0))
    hi = max(lo + 1, min(n_total, sf1))
    valid_indices = [idx for idx in range(lo, max(lo + 1, hi - 1)) if not tt.blank_step[idx]]
    if not valid_indices:
        return SectionArea((0, 0, orig_w, orig_h), "whole picture")

    n_pts = min(30, len(valid_indices))
    n_cells = len(tt.cell_score)
    chosen: list[int] = []
    for i in range(n_pts):
        raw_i = valid_indices[int(i * len(valid_indices) / n_pts)]
        best_i = raw_i
        if n_cells > 0:
            best_jump = 10**9
            for off in (0, 2, -2, 3, -3, 1, -1):
                cand_i = max(lo, min(hi - 2, raw_i + off))
                if tt.blank_step[cand_i]:
                    continue
                jump = int((tt.cell_score[min(n_cells - 1, cand_i)] >= tt.thresh).sum())
                if jump < best_jump:
                    best_jump, best_i = jump, cand_i
                    if jump == 0:
                        break
        chosen.append(best_i)
    th, tw = tt.th, tt.tw

    pix_ignore = None
    if non_static_cells is not None and non_static_cells.any():
        dil = cv2.dilate(non_static_cells.astype(np.uint8), np.ones((3, 3), np.uint8))
        pix_ignore = cv2.resize(dil, (tw, th), interpolation=cv2.INTER_NEAREST) > 0

    a_small: list[np.ndarray] = []
    b_small: list[np.ndarray] = []
    sample_bgr = [tt.bgr_frame(idx) for idx in chosen[:12]] if pix_ignore is not None and len(chosen) >= 2 else []
    ref_bg = np.median(np.stack(sample_bgr), axis=0).astype(np.uint8) if sample_bgr else None
    mask3 = pix_ignore[:, :, None] if pix_ignore is not None else None
    for idx in chosen:
        nxt_idx = min(n_total - 1, idx + 1)
        fa = tt.bgr_frame(idx)
        fb = tt.bgr_frame(nxt_idx)
        if mask3 is not None and ref_bg is not None:
            fa = np.where(mask3, ref_bg, fa)
            fb = np.where(mask3, ref_bg, fb)
        a_small.append(fa)
        b_small.append(fb)

    px_scale = max(0.5, tw / 640.0)
    live_widen = max(4, int(round(LIVE_WIDEN * px_scale)))
    join_dist = max(5, int(round(JOIN_DISTANCE * px_scale)))
    moving = np.zeros((th, tw), np.int32)
    for k in range(len(a_small)):
        d_short = _max_ch_diff(a_small[k], b_small[k]) > PIXEL_DELTA
        if float(d_short.mean()) <= 0.22:
            moving += d_short
    live = moving >= max(LIVE_MIN_POINTS, int(round(0.18 * len(a_small))))
    if live.any():
        live = cv2.dilate(live.astype(np.uint8), np.ones((2 * live_widen + 1,) * 2, np.uint8)) > 0
    if pix_ignore is not None:
        live |= pix_ignore

    changed = np.zeros((th, tw), bool)
    steady_pairs: list[int] = []
    for n, (prev, nxt) in enumerate(zip(a_small, a_small[1:])):
        pair = _max_ch_diff(prev, nxt) > PIXEL_DELTA
        changed |= pair
        if pair.mean() <= SCENE_CHANGE:
            steady_pairs.append(n)
    slide = changed & ~live

    sx, sy = orig_w / float(tw), orig_h / float(th)

    def to_orig(bx0: int, by0: int, bx1: int, by1: int) -> tuple[int, int, int, int]:
        ox0 = 0 if bx0 <= 2 else min(orig_w - 1, int(round(bx0 * sx)))
        oy0 = 0 if by0 <= 2 else min(orig_h - 1, int(round(by0 * sy)))
        ox1 = orig_w if bx1 >= tw - 2 else max(ox0 + 1, min(orig_w, int(round(bx1 * sx))))
        oy1 = orig_h if by1 >= th - 2 else max(oy0 + 1, min(orig_h, int(round(by1 * sy))))
        return ox0, oy0, ox1, oy1

    med_bgr = np.median(np.stack(a_small), axis=0).astype(np.uint8)
    framed = _framed_slide(a_small, steady_pairs if slide.mean() >= MIN_SLIDE_SHARE else [], live, slide, sx, sy)
    if framed is not None:
        (bx0, by0, bx1, by1), share = framed
        bx0, by0, bx1, by1 = _trim_dilation_halo(med_bgr, slide, (bx0, by0, bx1, by1))
        bx0, by0, bx1, by1 = _refine_slide_box_outward(med_bgr, slide, live, (bx0, by0, bx1, by1), sx, sy)
        bx0, by0, bx1, by1 = _trim_dilation_halo(med_bgr, slide, (bx0, by0, bx1, by1))
        box = to_orig(bx0, by0, bx1, by1)
        how: Literal["framed", "groups", "whole picture"] = "framed"
    elif slide.mean() >= MIN_SLIDE_SHARE:
        bx0, by0, bx1, by1 = _slide_groups_box(slide, join_dist, px_scale)
        bx0, by0, bx1, by1 = _grow_over_background(med_bgr, live, (bx0, by0, bx1, by1))
        bx0, by0, bx1, by1 = _refine_slide_box_outward(med_bgr, slide, live, (bx0, by0, bx1, by1), sx, sy)
        bw, bh = bx1 - bx0, by1 - by0
        if bw * bh < MIN_FRAME_SHARE * tw * th or bh < 0.38 * th or bw < 0.30 * tw:
            return SectionArea((0, 0, orig_w, orig_h), "whole picture")
        is_full_span = (bx0 <= 2 and bx1 >= tw - 2 and by0 <= 2 and by1 >= th - 2)
        ar_disp = (bw * sx) / max(1.0, bh * sy)
        if not is_full_span and not (SLIDE_PROPORTIONS[0] <= ar_disp <= SLIDE_PROPORTIONS[1]):
            return SectionArea((0, 0, orig_w, orig_h), "whole picture")
        box = to_orig(bx0, by0, bx1, by1)
        how, share = "groups", None
    else:
        return SectionArea((0, 0, orig_w, orig_h), "whole picture")

    if non_static_cells is not None and non_static_cells.any():
        gh, gw = non_static_cells.shape
        gx0, gy0 = int(box[0] * gw / orig_w), int(box[1] * gh / orig_h)
        gx1, gy1 = max(gx0 + 1, int(round(box[2] * gw / orig_w))), max(gy0 + 1, int(round(box[3] * gh / orig_h)))
        if float(non_static_cells[gy0:gy1, gx0:gx1].mean()) >= 0.35:
            return SectionArea((0, 0, orig_w, orig_h), "whole picture")

    return SectionArea(box, how, share)
