"""YuNet 5-landmark face/mouth detector, stationary broadcast-card detector, and bounded parallel OCR."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from importlib import resources
import os
import threading

import cv2
import numpy as np

from ffdrive.core.words import words_of
from ffdrive.engines.ocr.interface import OcrEngine
from ffdrive.engines.video.sections.area import compute_ssim
from ffdrive.engines.video.sections.session import VideoSession
from ffdrive.engines.video.sections.timeline import TimelineTensors

_OCR_WORKERS = min(4, max(2, (os.cpu_count() or 4) // 2))
_OCR_SEMAPHORE = threading.BoundedSemaphore(_OCR_WORKERS)
_YUNET_LOCK = threading.Lock()
_YUNET_DETECTOR = None


def _get_yunet_detector():
    global _YUNET_DETECTOR
    if _YUNET_DETECTOR is None and hasattr(cv2, "FaceDetectorYN"):
        model_ref = resources.files("ffdrive.engines.video.sections").joinpath(
            "models/face_detection_yunet_2023mar.onnx"
        )
        with resources.as_file(model_ref) as model_path:
            if model_path.is_file():
                _YUNET_DETECTOR = cv2.FaceDetectorYN.create(str(model_path), "", (640, 360), 0.55, 0.3, 5000)
    return _YUNET_DETECTOR


def detect_faces_yunet(image_bgr: np.ndarray) -> list[tuple[tuple[int, int, int, int], np.ndarray, float]]:
    """Detect faces with 5 facial landmarks (`[((x, y, w, h), landmarks_5x2, score), ...]`) via YuNet."""
    if image_bgr is None or image_bgr.size == 0:
        return []
    if image_bgr.ndim == 2:
        image_bgr = cv2.cvtColor(image_bgr, cv2.COLOR_GRAY2BGR)
    h, w = image_bgr.shape[:2]
    if h < 32 or w < 32:
        return []

    scale = min(1.0, 640.0 / max(w, h))
    sw, sh = max(32, int(round(w * scale))), max(32, int(round(h * scale)))
    small = cv2.resize(image_bgr, (sw, sh), interpolation=cv2.INTER_AREA) if (sw, sh) != (w, h) else image_bgr

    with _YUNET_LOCK:
        detector = _get_yunet_detector()
        if detector is None:
            return []
        detector.setInputSize((sw, sh))
        _, raw = detector.detect(small)

    if raw is None or len(raw) == 0:
        return []
    inv_x, inv_y = w / float(sw), h / float(sh)
    out = []
    for row in raw:
        bx = max(0, int(round(float(row[0]) * inv_x)))
        by = max(0, int(round(float(row[1]) * inv_y)))
        bw = min(w - bx, max(1, int(round(float(row[2]) * inv_x))))
        bh = min(h - by, max(1, int(round(float(row[3]) * inv_y))))
        lms = row[4:14].reshape(5, 2).astype(np.float32).copy()
        lms[:, 0] *= inv_x
        lms[:, 1] *= inv_y
        out.append(((bx, by, bw, bh), lms, float(row[14])))
    return out


def mouth_roi_motion(frames_bgr: list[np.ndarray], lms: np.ndarray) -> float:
    """Mean inter-frame intensity delta inside the mouth-corner box across `frames_bgr`."""
    if len(frames_bgr) < 2 or frames_bgr[0] is None or frames_bgr[0].size == 0:
        return 0.0
    h, w = frames_bgr[0].shape[:2]
    mx = float((lms[3, 0] + lms[4, 0]) * 0.5)
    my = float((lms[3, 1] + lms[4, 1]) * 0.5)
    mw = max(14.0, float(np.hypot(lms[4, 0] - lms[3, 0], lms[4, 1] - lms[3, 1])) * 1.4)
    x0, x1 = max(0, int(mx - mw * 0.65)), min(w, int(mx + mw * 0.65))
    y0, y1 = max(0, int(my - mw * 0.55)), min(h, int(my + mw * 0.55))
    if x1 - x0 < 6 or y1 - y0 < 6:
        return 0.0
    pw, ph = x1 - x0, y1 - y0
    patches: list[np.ndarray] = []
    for f in frames_bgr:
        if f is None or f.size == 0:
            return 0.0
        aligned = cv2.resize(f, (w, h), interpolation=cv2.INTER_AREA) if f.shape[:2] != (h, w) else f
        roi = aligned[y0:y1, x0:x1]
        if roi.shape[:2] != (ph, pw):
            return 0.0
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
        patches.append(gray.astype(np.float32))
    return float(np.mean([float(np.mean(np.abs(patches[k + 1] - patches[k]))) for k in range(len(patches) - 1)]))


def detect_scene_text_boxes(gray_or_bgr: np.ndarray,
                            stationary_cells: np.ndarray | None = None) -> list[tuple[int, int, int, int]]:
    """Localize horizontal text-line or lower-third card boxes on a timeline frame via Sobel stroke morphology."""
    if gray_or_bgr is None or gray_or_bgr.size == 0:
        return []
    h, w = gray_or_bgr.shape[:2]
    if h < 16 or w < 32:
        return []
    px_s = max(0.5, w / 640.0)
    gray = cv2.cvtColor(gray_or_bgr, cv2.COLOR_BGR2GRAY) if gray_or_bgr.ndim == 3 else gray_or_bgr
    gx = np.abs(cv2.Sobel(gray, cv2.CV_16S, 1, 0, ksize=3))
    stroke = (gx >= 90).astype(np.uint8) * 255
    if stationary_cells is not None:
        stat_px = cv2.resize(stationary_cells.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0
        stroke = np.where(stat_px, stroke, 0).astype(np.uint8)
    kw_close, kh_close = max(7, int(round(15 * px_s))), max(2, int(round(3 * px_s)))
    kw_open, kh_open = max(4, int(round(7 * px_s))), max(2, int(round(2 * px_s)))
    kw_dil, kh_dil = max(5, int(round(9 * px_s))), max(3, int(round(5 * px_s)))
    closed = cv2.morphologyEx(stroke, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (kw_close, kh_close)))
    opened = cv2.morphologyEx(closed, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (kw_open, kh_open)))
    merged = cv2.dilate(opened, cv2.getStructuringElement(cv2.MORPH_RECT, (kw_dil, kh_dil)))
    n_lbl, _, stats, _ = cv2.connectedComponentsWithStats(merged, connectivity=8)
    min_bw = max(16, int(round(28 * px_s)))
    min_bh = max(4, int(round(6 * px_s)))
    min_area = max(50, int(round(140 * px_s * px_s)))
    boxes: list[tuple[int, int, int, int]] = []
    for lbl in range(1, n_lbl):
        bx, by, bw, bh, area = stats[lbl]
        if bw >= min_bw and min_bh <= bh <= int(0.48 * h) and bw >= 1.5 * bh and area >= min_area:
            patch = gray[by : by + bh, bx : bx + bw]
            if int(np.percentile(patch, 92)) - int(np.percentile(patch, 8)) >= 65:
                boxes.append((int(bx), int(by), int(bx + bw), int(by + bh)))
    return boxes


def polarity_read(ocr: OcrEngine, image_bgr: np.ndarray) -> str:
    """Read text via `ocr.read` across light and dark UIs, including dark title banners over light slide bodies."""
    if image_bgr is None or image_bgr.size == 0:
        return ""
    if image_bgr.ndim == 2:
        image_bgr = cv2.cvtColor(image_bgr, cv2.COLOR_GRAY2BGR)
    h, w = image_bgr.shape[:2]
    work = cv2.resize(image_bgr, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC) if max(h, w) < 420 else image_bgr
    with _OCR_SEMAPHORE:
        txt = ocr.read(work)
        if float(np.median(work)) < 85.0:
            if len(words_of(txt)) <= 2:
                inv_gray = 255 - np.max(work, axis=2)
                inv_txt = ocr.read(cv2.cvtColor(inv_gray, cv2.COLOR_GRAY2BGR))
                if len(words_of(inv_txt)) > len(words_of(txt)):
                    return inv_txt
        else:
            band_h = max(28, work.shape[0] // 7)
            top_band = work[:band_h]
            if (work.shape[0] >= 120
                    and float(np.median(top_band)) < 95.0
                    and float(np.median(work[band_h:])) >= 135.0):
                lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                if not lines or ":" not in lines[0] or len(words_of(lines[0])) < 4:
                    inv_top = 255 - cv2.cvtColor(top_band, cv2.COLOR_BGR2GRAY)
                    top_txt = ocr.read(cv2.cvtColor(inv_top, cv2.COLOR_GRAY2BGR)).strip()
                    top_cnt = Counter(words_of(top_txt))
                    top_set = set(top_cnt)
                    hdr_n = 0
                    while hdr_n < min(3, len(lines)) and set(words_of(lines[hdr_n])) <= top_set:
                        hdr_n += 1
                    hdr_cnt = Counter(words_of(" ".join(lines[:hdr_n])))
                    if top_cnt and bool(top_cnt - hdr_cnt) and not (hdr_cnt - top_cnt):
                        kept_body = lines[hdr_n:]
                        return "\n".join([top_txt, *kept_body]) if kept_body else top_txt
    return txt


def batch_polarity_read(ocr: OcrEngine, images: list[np.ndarray]) -> list[str]:
    """Read multiple pictures in parallel while keeping total concurrent OCR calls bounded."""
    if not images:
        return []
    if len(images) == 1:
        return [polarity_read(ocr, images[0])]
    with ThreadPoolExecutor(max_workers=min(_OCR_WORKERS, len(images))) as pool:
        return list(pool.map(lambda img: polarity_read(ocr, img), images))


def dedup_ocr_lines(texts: list[str]) -> str:
    """Join unique normalized lines across multiple keyframe readings in reading order."""
    seen: set[str] = set()
    out: list[str] = []
    for txt in texts:
        for ln in txt.splitlines():
            norm = " ".join(words_of(ln))
            if norm and norm not in seen:
                seen.add(norm)
                out.append(ln.strip())
    return "\n".join(out)


def extract_camera_overlay_cards(session: VideoSession, tt: TimelineTensors, start_s: float, end_s: float,
                                 ocr: OcrEngine) -> list[tuple[float, float, np.ndarray, str]]:
    """Find persistent stationary lower-third or KPI graphic cards inside `[start_s, end_s]`."""
    dur = end_s - start_s
    if dur < 4.0:
        return []
    f0 = max(0, int(round(start_s * tt.fps)))
    f1 = min(len(tt.frames), int(round(end_s * tt.fps)))
    d_step = max(1, int(round(1.0 * tt.fps)))
    if f1 - f0 < 3 * d_step:
        return []

    gh, gw = tt.blk_ptp.shape[1], tt.blk_ptp.shape[2]
    step_idx = max(max(2, int(round(2.5 * tt.fps))), int(round((f1 - f0) / 120)))
    step_s = step_idx * tt.step_s
    min_card_w = max(32, int(round(64 * tt.tw / 640.0)))
    raw_hits: list[tuple[float, tuple[int, int, int, int]]] = []

    for idx in range(f0 + d_step, f1 - d_step, step_idx):
        diff_win = np.maximum(
            np.abs(tt.frames[idx].astype(np.int16) - tt.frames[idx - d_step].astype(np.int16)),
            np.abs(tt.frames[idx + d_step].astype(np.int16) - tt.frames[idx].astype(np.int16)),
        )
        stat_cells = diff_win[: gh * 8, : gw * 8].reshape(gh, 8, gw, 8).transpose(0, 2, 1, 3).max(axis=(2, 3)) <= 22
        boxes = detect_scene_text_boxes(tt.frames[idx], stat_cells)
        if boxes:
            ux0, uy0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
            ux1, uy1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
            if (uy1 - uy0) <= int(0.45 * tt.th) and (len(boxes) >= 2 or (ux1 - ux0) >= min_card_w):
                raw_hits.append((idx * tt.step_s, (ux0, uy0, ux1, uy1)))

    if not raw_hits:
        return []

    groups: list[list[tuple[float, tuple[int, int, int, int]]]] = []
    for t_s, ubox in raw_hits:
        if groups and (t_s - groups[-1][-1][0]) <= step_s + 1.5:
            groups[-1].append((t_s, ubox))
        else:
            groups.append([(t_s, ubox)])

    sx = session.width / float(tt.tw)
    sy = session.height / float(tt.th)
    crops_to_read: list[np.ndarray] = []
    windows: list[tuple[float, float]] = []

    for grp in groups:
        if len(grp) < 2 and dur >= 8.0:
            continue
        grp_dur = grp[-1][0] - grp[0][0]
        if grp_dur > 18.0 and len(grp) >= 4:
            sub_stride = max(1, int(round(18.0 / step_s)))
            sub_items = [grp[k] for k in range(0, len(grp), sub_stride)]
            if grp[-1][0] - sub_items[-1][0] >= 6.0:
                sub_items.append(grp[-1])
        else:
            sub_items = [grp[len(grp) // 2]]

        grp_win_start = len(windows)
        prev_gray_patch: np.ndarray | None = None
        for idx_sub, (sub_t, (bx0, by0, bx1, by1)) in enumerate(sub_items):
            fi = min(len(tt.frames) - 1, int(round(sub_t * tt.fps)))
            g_patch = tt.frames[fi, by0:by1, bx0:bx1]
            c_end_ext = (min(end_s, grp[-1][0] + step_s * 0.5)
                         if idx_sub == len(sub_items) - 1 else sub_items[idx_sub + 1][0])
            if (len(windows) > grp_win_start and prev_gray_patch is not None
                    and g_patch.size > 0 and compute_ssim(prev_gray_patch, g_patch, width=160) >= 0.90):
                windows[-1] = (windows[-1][0], round(c_end_ext, 3))
                continue
            fr = session.frame_at(sub_t)
            if fr is None:
                continue
            x0 = max(0, int(bx0 * sx) - 16)
            y0 = max(0, int(by0 * sy) - 16)
            x1 = min(session.width, int(bx1 * sx) + 16)
            y1 = min(session.height, int(by1 * sy) + 16)
            if x1 - x0 < 48 or y1 - y0 < 18:
                continue
            c_img = fr[y0:y1, x0:x1].copy()
            if len(windows) > grp_win_start and compute_ssim(crops_to_read[-1], c_img, width=240) >= 0.91:
                windows[-1] = (windows[-1][0], round(c_end_ext, 3))
                prev_gray_patch = g_patch
                continue
            c_start = max(start_s, grp[0][0] - step_s * 0.5) if idx_sub == 0 else sub_t
            c_end = min(end_s, (grp[-1][0] + step_s * 0.5)
                        if (len(sub_items) == 1 or idx_sub == len(sub_items) - 1) else sub_items[idx_sub + 1][0])
            if c_end - c_start >= 1.5:
                crops_to_read.append(c_img)
                windows.append((round(c_start, 3), round(c_end, 3)))
                prev_gray_patch = g_patch

    if not crops_to_read:
        return []

    texts = batch_polarity_read(ocr, crops_to_read)
    kept: list[tuple[float, float, np.ndarray, str]] = []
    for (c_start, c_end), crop_bgr, txt in zip(windows, crops_to_read, texts):
        toks = words_of(txt)
        alpha_words = [w for w in toks if sum(c.isalpha() for c in w) >= 3]
        if len(toks) < 3 or len(alpha_words) < 2:
            continue
        clean_txt = "\n".join(ln.strip() for ln in txt.splitlines() if words_of(ln))
        tok_set = set(toks)
        if kept:
            prev_s, prev_e, prev_crop, prev_txt = kept[-1]
            prev_set = set(words_of(prev_txt))
            overlap = len(tok_set & prev_set) / max(1, min(len(tok_set), len(prev_set)))
            if overlap >= 0.70 and (c_start - prev_e) <= 4.0:
                best_txt = clean_txt if len(tok_set) > len(prev_set) else prev_txt
                best_crop = crop_bgr if len(tok_set) > len(prev_set) else prev_crop
                kept[-1] = (prev_s, max(prev_e, c_end), best_crop, best_txt)
                continue
        kept.append((c_start, c_end, crop_bgr, clean_txt))
    return kept
