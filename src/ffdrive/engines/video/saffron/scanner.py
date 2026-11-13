"""Streaming screen scanner, slide-box finder, blinking-cursor masker, and targeted window zoom."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import subprocess
from typing import Literal

import cv2
import numpy as np

from ffdrive.core.models import ScreenKind
from ffdrive.core.words import words_of
from ffdrive.engines.ocr.interface import OcrEngine

ANALYSIS_WIDTH = 640
SAMPLE_STEP_S = 0.25  # 4 Hz timeline skim: fast via grab(), fine enough for 1.2s+ quick holds
PIXEL_DELTA = 36  # grey delta for slide-area & live-region sampling
SCAN_PIXEL_DELTA = 42  # blurred max-RGB channel delta for timeline state changes
MIN_CHANGED_PIXELS = 150
MOTION_PIXELS = 3 * MIN_CHANGED_PIXELS
MOTION_RUN_S = 5

LIVE_MIN_POINTS = 3
LIVE_WIDEN = 8
JOIN_DISTANCE = 10
MIN_GROUP_SHARE = 0.05
SLIDE_PROPORTIONS = (1.2, 1.9)
MIN_FRAME_SHARE = 0.15
BORDER_PERSISTS = 0.9
BORDER_COVERED = 0.7
MIN_CONTENT_SHARE = 0.25
EDGE_LOW, EDGE_HIGH = 20, 60
SCENE_CHANGE = 0.5
MIN_SLIDE_SHARE = 0.001
BG_TOLERANCE = 16
BG_SHARE = 0.9
POINT_GAP_S = 0.5

BLANK_SHARE = 0.999
BLANK_TOLERANCE = 16
BORDER_DARK = 16
BORDER_MIN_AREA = 0.25
SPEAKER_FACE_SHARE = 0.12
SPEAKER_MAX_WORDS = 5
BRIEF_HOLD_MIN_S = 1.1

_CASCADE: cv2.CascadeClassifier | None = None


def haar_faces(image_bgr: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Frontal face boxes `(x, y, w, h)` using OpenCV's bundled Haar cascade."""
    global _CASCADE
    if _CASCADE is None:
        _CASCADE = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    found = _CASCADE.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(40, 40))
    return [(int(x), int(y), int(w), int(h)) for x, y, w, h in found] if len(found) else []


@dataclass(eq=False)
class SlideArea:
    """Detected slide region and live-video mask in full-resolution coordinates."""

    box: tuple[int, int, int, int]
    ignore: np.ndarray | None
    how: Literal["framed", "groups", "whole picture"] | None = None
    share: float | None = None


@dataclass(frozen=True)
class Stretch:
    """A settled interval `[start_s, end_s]` and the timestamp `picture_s` where its clean picture was last seen."""

    start_s: float
    end_s: float
    picture_s: float


@dataclass(frozen=True)
class TimelineScan:
    """Summary of the streaming 4 Hz video scan."""

    stretches: list[Stretch]
    brief_holds: list[Stretch]
    motion_share: float


@dataclass(eq=False)
class _SamplePoint:
    a: np.ndarray
    b: np.ndarray
    faces: np.ndarray


def find_slide_area(
    video: Path,
    *,
    points: int = 30,
    progress: Callable[[float], None] | None = None,
) -> SlideArea:
    """Sample `video` at evenly spaced `0.5s` pairs to locate the slide rectangle and live webcam mask."""
    cap = cv2.VideoCapture(str(video))
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
        duration = (frames / fps) if frames > 0 and fps > 0 else 0.0
        span = max(duration - 1.0, 0.0)
        reduced: list[_SamplePoint] = []
        full_size: tuple[int, int] | None = None
        for i in range(points):
            t = (i + 0.5) * span / points
            a = _seek_frame(cap, t)
            b = _seek_frame(cap, t + POINT_GAP_S)
            if a is not None and b is not None:
                full_size = (a.shape[1], a.shape[0])
                reduced.append(_reduce_pair(a, b))
            if progress is not None:
                progress((i + 1) / points)
    finally:
        cap.release()
    if not reduced or full_size is None:
        raise ValueError(f"no pictures could be read from {video}")
    return _area_from_points(reduced, full_size)


def _seek_frame(cap: cv2.VideoCapture, t_s: float) -> np.ndarray | None:
    cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t_s) * 1000.0)
    ok, frame = cap.read()
    return frame if ok else None


def _reduce_pair(a: np.ndarray, b: np.ndarray) -> _SamplePoint:
    full_h, full_w = a.shape[:2]
    scale = ANALYSIS_WIDTH / float(full_w)
    size = (ANALYSIS_WIDTH, max(1, round(full_h * scale)))
    faces = np.zeros(size[::-1], dtype=bool)
    for x, y, w, h in haar_faces(a):
        faces[round(y * scale) : round((y + h) * scale), round(x * scale) : round((x + w) * scale)] = True
    ga = cv2.resize(cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), size, interpolation=cv2.INTER_AREA)
    gb = cv2.resize(cv2.cvtColor(b, cv2.COLOR_BGR2GRAY), size, interpolation=cv2.INTER_AREA)
    return _SamplePoint(ga, gb, faces)


def _area_from_points(points: list[_SamplePoint], full_size: tuple[int, int]) -> SlideArea:
    full_w, full_h = full_size
    scale = ANALYSIS_WIDTH / float(full_w)
    size = points[0].a.shape[::-1]
    a_small = [p.a for p in points]

    moving = np.zeros(size[::-1], np.int32)
    for p, q in zip(points, points[1:]):
        moving += (np.abs(p.a.astype(np.int16) - p.b) > PIXEL_DELTA) & (
            np.abs(p.b.astype(np.int16) - q.a) > PIXEL_DELTA
        )
    faces = np.zeros(size[::-1], np.int32)
    for p in points:
        faces += p.faces
    raw_live = (moving >= LIVE_MIN_POINTS) | (faces >= LIVE_MIN_POINTS)
    if raw_live.any():
        raw_live = cv2.dilate(raw_live.astype(np.uint8), np.ones((2 * LIVE_WIDEN + 1,) * 2, np.uint8)) > 0
    live = _filter_peripheral_webcam_mask(raw_live, faces >= LIVE_MIN_POINTS)

    changed = np.zeros(size[::-1], bool)
    steady_pairs: list[int] = []
    for n, (prev, nxt) in enumerate(zip(a_small, a_small[1:])):
        pair = np.abs(prev.astype(np.int16) - nxt) > PIXEL_DELTA
        changed |= pair
        if pair.mean() <= SCENE_CHANGE:
            steady_pairs.append(n)
    slide = changed & ~live

    if slide.mean() < MIN_SLIDE_SHARE:
        return SlideArea((0, 0, full_w, full_h), _scaled_mask(live, (0, 0, full_w, full_h), scale), "whole picture")

    framed = _framed_slide(a_small, steady_pairs, live)
    if framed is not None:
        (x0, y0, x1, y1), share = framed
        how: Literal["framed", "groups"] = "framed"
    else:
        x0, y0, x1, y1 = _slide_groups_box(slide)
        median = np.median(np.stack(a_small), axis=0).astype(np.uint8)
        x0, y0, x1, y1 = _grow_over_background(median, live, (x0, y0, x1, y1))
        how, share = "groups", None

    box = (round(x0 / scale), round(y0 / scale), min(full_w, round(x1 / scale)), min(full_h, round(y1 / scale)))
    return SlideArea(box, _scaled_mask(live, box, scale), how, share)


def _framed_slide(
    pictures: list[np.ndarray], steady_pairs: list[int], live: np.ndarray
) -> tuple[tuple[int, int, int, int], float] | None:
    h, w = pictures[0].shape
    widen = np.ones((3, 3), np.uint8)
    edges = [cv2.dilate(cv2.Canny(p, EDGE_LOW, EDGE_HIGH), widen) > 0 for p in pictures]
    content = np.zeros((h, w), np.int32)
    for n in steady_pairs:
        content += edges[n] ^ edges[n + 1]
    content[live] = 0
    total = int(content.sum())
    if total == 0:
        return None
    seen = np.zeros((h, w), np.int32)
    for picture in pictures:
        framed = cv2.copyMakeBorder(picture, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
        seen += cv2.dilate(cv2.Canny(framed, EDGE_LOW, EDGE_HIGH), widen)[1:-1, 1:-1] > 0
    border = (seen >= BORDER_PERSISTS * len(pictures)).astype(np.uint8)
    contours, _ = cv2.findContours(border, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    best: tuple[int, tuple[int, int, int, int], float] | None = None
    for x, y, cw, ch in {cv2.boundingRect(c) for c in contours}:
        if cw * ch < MIN_FRAME_SHARE * w * h or not SLIDE_PROPORTIONS[0] <= cw / ch <= SLIDE_PROPORTIONS[1]:
            continue
        edge = np.concatenate(
            [border[y, x : x + cw], border[y + ch - 1, x : x + cw], border[y : y + ch, x], border[y : y + ch, x + cw - 1]]
        )
        inside = int(content[y : y + ch, x : x + cw].sum())
        if edge.mean() < BORDER_COVERED or inside < MIN_CONTENT_SHARE * total:
            continue
        if best is None or cw * ch < best[0]:
            best = (cw * ch, (x, y, x + cw, y + ch), inside / total)
    if best is None:
        return None
    x0, y0, x1, y1 = best[1]
    return (0 if x0 <= 2 else x0, 0 if y0 <= 2 else y0, w if x1 >= w - 2 else x1, h if y1 >= h - 2 else y1), best[2]


def _slide_groups_box(slide: np.ndarray) -> tuple[int, int, int, int]:
    joined = cv2.dilate(slide.astype(np.uint8), np.ones((2 * JOIN_DISTANCE + 1,) * 2, np.uint8))
    count, labels = cv2.connectedComponents(joined)
    sizes = np.bincount(labels[slide], minlength=count)
    sizes[0] = 0
    keep = sizes >= MIN_GROUP_SHARE * sizes.max()
    ys, xs = np.nonzero(slide & keep[labels])
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def _grow_over_background(
    median: np.ndarray, live: np.ndarray, box: tuple[int, int, int, int]
) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = box
    h, w = median.shape
    inside = median[y0:y1, x0:x1][~live[y0:y1, x0:x1]]
    bg = int(np.bincount(inside.ravel(), minlength=256).argmax()) if inside.size else 255
    looks_like_bg = (np.abs(median.astype(np.int16) - bg) <= BG_TOLERANCE) | live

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


def _scaled_mask(live: np.ndarray, box: tuple[int, int, int, int], scale: float) -> np.ndarray | None:
    if not live.any():
        return None
    full_h, full_w = round(live.shape[0] / scale), round(live.shape[1] / scale)
    big = cv2.resize(live.astype(np.uint8), (full_w, full_h), interpolation=cv2.INTER_NEAREST) > 0
    x0, y0, x1, y1 = box
    mask = big[y0:y1, x0:x1]
    return mask if mask.any() else None


def _filter_peripheral_webcam_mask(raw_live: np.ndarray, face_hits: np.ndarray) -> np.ndarray:
    """Keep compact peripheral PiP webcam overlays while never masking out center animated diagrams."""
    if not raw_live.any():
        return raw_live
    h, w = raw_live.shape
    total_area = float(h * w)
    high_global_motion = float(raw_live.mean()) > 0.25
    num_cc, labels, stats, _ = cv2.connectedComponentsWithStats(raw_live.astype(np.uint8))
    keep = np.zeros_like(raw_live, dtype=bool)
    for cid in range(1, num_cc):
        comp_area = float(stats[cid, cv2.CC_STAT_AREA])
        if comp_area > 0.18 * total_area:
            continue
        comp = labels == cid
        has_face = bool(face_hits[comp].any())
        if high_global_motion and not has_face:
            continue
        x0 = int(stats[cid, cv2.CC_STAT_LEFT])
        y0 = int(stats[cid, cv2.CC_STAT_TOP])
        cw = int(stats[cid, cv2.CC_STAT_WIDTH])
        ch = int(stats[cid, cv2.CC_STAT_HEIGHT])
        near_edge = (x0 <= 0.15 * w) or (x0 + cw >= 0.85 * w) or (y0 <= 0.15 * h) or (y0 + ch >= 0.85 * h)
        if has_face or near_edge:
            keep |= comp
    return keep


def _max_channel_changed_pixels(a_bgr: np.ndarray, b_bgr: np.ndarray, ignore: np.ndarray | None) -> int:
    """Count structured changed pixels outside `ignore`, ignoring blinking cursors and ambient dust specks."""
    diff_map = np.max(np.abs(a_bgr.astype(np.int16) - b_bgr.astype(np.int16)), axis=2) > SCAN_PIXEL_DELTA
    if ignore is not None:
        diff_map &= ~ignore
    n_raw = int(np.count_nonzero(diff_map))
    if n_raw < MIN_CHANGED_PIXELS:
        return 0
    if n_raw <= 500:
        num_cc, labels, stats, _ = cv2.connectedComponentsWithStats(diff_map.astype(np.uint8))
        keep_cc = np.zeros(num_cc, dtype=bool)
        for cid in range(1, num_cc):
            if int(stats[cid, cv2.CC_STAT_AREA]) >= 16:
                keep_cc[cid] = True
        ys, xs = np.nonzero(keep_cc[labels])
        kept = int(ys.size)
        if kept < MIN_CHANGED_PIXELS:
            return 0
        if int(xs.max() - xs.min() + 1) <= 24 and int(ys.max() - ys.min() + 1) <= 44:
            return 0
        return kept
    return n_raw


def scan_timeline(
    video: Path,
    *,
    area: SlideArea,
    duration_s: float,
    min_stretch_s: float = 3.0,
    progress: Callable[[float], None] | None = None,
) -> TimelineScan:
    """Single-pass streaming scan (4 Hz via `grab`/`retrieve`) yielding stretches, brief holds, and motion share."""
    cap = cv2.VideoCapture(str(video))
    x0, y0, x1, y1 = area.box
    crop_w, crop_h = max(1, x1 - x0), max(1, y1 - y0)
    small_size = (ANALYSIS_WIDTH, max(1, round(crop_h * ANALYSIS_WIDTH / float(crop_w))))
    ignore_small = (
        cv2.resize(area.ignore.astype(np.uint8), small_size, interpolation=cv2.INTER_NEAREST) > 0
        if area.ignore is not None
        else None
    )

    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    ref: np.ndarray | None = None
    ref_start_s = 0.0
    ref_seen_s = 0.0

    cand: np.ndarray | None = None
    cand_start_s = 0.0
    cand_seen_s = 0.0

    stretches: list[Stretch] = []
    brief_holds: list[Stretch] = []
    least_per_sec: dict[int, int] = {}
    last_eval_s = -1.0
    last_reported = 0.0
    frame_idx = 0

    def _confirm(new_start_s: float, prev_seen_s: float) -> None:
        nonlocal ref_start_s
        if new_start_s > ref_start_s:
            stretches.append(Stretch(ref_start_s, new_start_s, max(ref_start_s, min(new_start_s, prev_seen_s))))
        ref_start_s = new_start_s

    try:
        while cap.grab():
            pos_ms = cap.get(cv2.CAP_PROP_POS_MSEC)
            now_s = (pos_ms / 1000.0) if pos_ms > 0 or frame_idx == 0 else (frame_idx / fps)
            if frame_idx > 0 and now_s <= last_eval_s:
                now_s = frame_idx / fps
            frame_idx += 1

            need_confirm_check = cand is not None and (now_s - cand_start_s) >= min_stretch_s
            if last_eval_s >= 0.0 and (now_s - last_eval_s) < (SAMPLE_STEP_S - 0.01) and not need_confirm_check:
                continue

            ok, raw = cap.retrieve()
            if not ok or raw is None:
                continue
            last_eval_s = now_s

            if progress is not None and duration_s > 0:
                share = min(1.0, now_s / duration_s)
                if share >= last_reported + 0.02:
                    last_reported = share
                    progress(share)

            cropped = raw[y0:y1, x0:x1]
            small = cv2.blur(cv2.resize(cropped, small_size, interpolation=cv2.INTER_AREA), (3, 3))

            if ref is None:
                ref, ref_start_s, ref_seen_s = small, 0.0, now_s
                least_per_sec[int(now_s)] = 0
                continue

            if (
                cand is not None
                and (now_s - cand_start_s) >= min_stretch_s
                and _max_channel_changed_pixels(small, cand, ignore_small) >= MIN_CHANGED_PIXELS
            ):
                _confirm(cand_start_s, ref_seen_s)
                ref, ref_seen_s, cand = cand, cand_seen_s, None

            count = _max_channel_changed_pixels(small, ref, ignore_small)
            sec = int(now_s)
            least_per_sec[sec] = min(least_per_sec.get(sec, count), count)

            if count < MIN_CHANGED_PIXELS:
                if cand is not None and (cand_seen_s - cand_start_s) >= BRIEF_HOLD_MIN_S:
                    brief_holds.append(Stretch(cand_start_s, now_s, cand_seen_s))
                cand, ref_seen_s = None, now_s
            elif cand is None or _max_channel_changed_pixels(small, cand, ignore_small) >= MIN_CHANGED_PIXELS:
                if cand is not None and (cand_seen_s - cand_start_s) >= BRIEF_HOLD_MIN_S:
                    brief_holds.append(Stretch(cand_start_s, now_s, cand_seen_s))
                cand, cand_start_s, cand_seen_s = small, now_s, now_s
            else:
                cand_seen_s = now_s
                if (now_s - cand_start_s) >= min_stretch_s:
                    _confirm(cand_start_s, ref_seen_s)
                    ref, ref_seen_s, cand = cand, cand_seen_s, None
    finally:
        cap.release()

    end_s = max(duration_s, last_eval_s)
    if cand is not None:
        if (end_s - cand_start_s) >= min_stretch_s:
            _confirm(cand_start_s, ref_seen_s)
            ref_seen_s = cand_seen_s
        elif (end_s - cand_start_s) >= BRIEF_HOLD_MIN_S:
            brief_holds.append(Stretch(cand_start_s, end_s, max(cand_start_s, cand_seen_s)))

    if ref is not None and end_s > ref_start_s:
        stretches.append(Stretch(ref_start_s, end_s, max(ref_start_s, min(end_s, ref_seen_s))))

    if progress is not None:
        progress(1.0)

    return TimelineScan(
        stretches=_split_long(stretches),
        brief_holds=brief_holds,
        motion_share=_compute_motion_share(least_per_sec, duration_s),
    )


def _split_long(stretches: list[Stretch], every_s: float = 120.0) -> list[Stretch]:
    out: list[Stretch] = []
    for s in stretches:
        start = s.start_s
        while s.end_s - start > every_s:
            out.append(Stretch(start, start + every_s, start + every_s - 0.5))
            start += every_s
        out.append(Stretch(start, s.end_s, max(start, s.picture_s)))
    return out


def _compute_motion_share(least_per_sec: dict[int, int], duration_s: float) -> float:
    if duration_s <= 0 or not least_per_sec:
        return 0.0
    moving = sorted(sec for sec, cnt in least_per_sec.items() if cnt >= MOTION_PIXELS)
    in_runs = 0
    run: list[int] = []
    for sec in [*moving, None]:
        if run and (sec is None or sec != run[-1] + 1):
            if len(run) >= MOTION_RUN_S:
                in_runs += len(run)
            run = []
        if sec is not None:
            run.append(sec)
    return min(1.0, in_runs / duration_s)


def extract_cropped_frame(video: Path, stretch: Stretch, area: SlideArea, *, before_end_s: float = 0.4) -> np.ndarray | None:
    """Seek with `ffmpeg` near `stretch.picture_s` and crop to `area.box`."""
    seen = stretch.picture_s if stretch.picture_s > stretch.start_s else stretch.end_s
    candidates = dict.fromkeys(
        (max(stretch.start_s, seen - before_end_s), max(stretch.start_s, seen - 0.05), stretch.start_s)
    )
    for t_s in candidates:
        frame = picture_at(video, t_s)
        if frame is not None:
            x0, y0, x1, y1 = area.box
            return frame[y0:y1, x0:x1].copy()
    return None


def picture_at(video: Path, t_s: float) -> np.ndarray | None:
    """Decode the exact frame at or after `t_s` via `ffmpeg`."""
    out = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-ss", f"{max(0.0, t_s):.3f}", "-i", str(video), "-frames:v", "1", "-f", "image2pipe", "-c:v", "bmp", "-"],
        capture_output=True,
    ).stdout
    if not out:
        return None
    return cv2.imdecode(np.frombuffer(out, np.uint8), cv2.IMREAD_COLOR)


def zoom_best_frame_in_window(
    video: Path,
    start_s: float,
    end_s: float,
    *,
    area: SlideArea,
    brief_holds: list[Stretch],
) -> tuple[float, np.ndarray] | None:
    """Zoom into `[start_s, end_s]` to pick the sharpest, cleanest unoccluded frame for VLM gap rescue."""
    # Prefer an already-detected brief plateau inside the window if one exists
    overlapping = [
        h for h in brief_holds if min(end_s, h.end_s) - max(start_s, h.start_s) >= 0.6
    ]
    if overlapping:
        best_hold = max(overlapping, key=lambda h: h.end_s - h.start_s)
        img = extract_cropped_frame(video, best_hold, area, before_end_s=0.2)
        if img is not None and not is_blank(img):
            return best_hold.picture_s, remove_black_borders(img)

    dur = max(0.2, end_s - start_s)
    n_probes = min(7, max(3, int(round(dur / 0.5))))
    times = [start_s + (i + 0.5) * dur / n_probes for i in range(n_probes)]
    best: tuple[float, float, np.ndarray] | None = None
    x0, y0, x1, y1 = area.box
    for t_s in times:
        raw = picture_at(video, t_s)
        if raw is None:
            continue
        crop = raw[y0:y1, x0:x1].copy()
        if is_blank(crop):
            continue
        clean = remove_black_borders(crop)
        gray = cv2.cvtColor(clean, cv2.COLOR_BGR2GRAY)
        sharp = float(cv2.Laplacian(gray, cv2.CV_32F).var())
        face_share = sum(w * h for _, _, w, h in haar_faces(clean)) / float(max(1, gray.size))
        score = sharp * (1.0 - min(0.8, 2.5 * face_share))
        if best is None or score > best[0]:
            best = (score, t_s, clean)
    return (best[1], best[2]) if best is not None else None


def is_blank(image_bgr: np.ndarray) -> bool:
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    near_median = np.abs(gray.astype(np.int16) - int(np.median(gray))) <= BLANK_TOLERANCE
    return bool(near_median.mean() >= BLANK_SHARE)


def remove_black_borders(image_bgr: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    rows = np.flatnonzero(gray.max(axis=1) > BORDER_DARK)
    cols = np.flatnonzero(gray.max(axis=0) > BORDER_DARK)
    if rows.size == 0 or cols.size == 0:
        return image_bgr
    y0, y1, x0, x1 = int(rows[0]), int(rows[-1]) + 1, int(cols[0]), int(cols[-1]) + 1
    if (y1 - y0) * (x1 - x0) < BORDER_MIN_AREA * gray.size:
        return image_bgr
    return image_bgr[y0:y1, x0:x1]


def classify_and_read(image_bgr: np.ndarray, ocr: OcrEngine) -> tuple[ScreenKind, np.ndarray, str, float]:
    """Classify `image_bgr` into blank/speaker/slide, read its text (with dark-mode lift fallback), and score edges."""
    if is_blank(image_bgr):
        return ScreenKind.BLANK, image_bgr, "", 0.0
    clean = remove_black_borders(image_bgr)
    text = read_slide_text(clean, ocr)
    face_area = sum(w * h for _, _, w, h in haar_faces(clean))
    if face_area >= SPEAKER_FACE_SHARE * clean.shape[0] * clean.shape[1] and len(words_of(text)) <= SPEAKER_MAX_WORDS:
        return ScreenKind.SPEAKER_ONLY, clean, "", 0.0
    gray = cv2.cvtColor(clean, cv2.COLOR_BGR2GRAY)
    edges = float((cv2.Canny(gray, 35, 100) > 0).mean())
    return ScreenKind.SLIDE, clean, text, edges


def read_slide_text(image_bgr: np.ndarray, ocr: OcrEngine) -> str:
    """Read text via `ocr`, falling back to a lifted/upscaled dark-canvas view when dark UI text is sparse."""
    primary = ocr.read(image_bgr)
    if len(words_of(primary)) > 2:
        return primary
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    med = float(np.median(gray))
    bright_card = float((gray >= 185).mean()) >= 0.10
    if med >= 75.0 or bright_card or int(np.ptp(gray)) < 24:
        return primary
    lifted = _dark_canvas_to_ink_on_white(image_bgr)
    alt = ocr.read(lifted)
    return alt if len(words_of(alt)) > len(words_of(primary)) else primary


def _dark_canvas_to_ink_on_white(image_bgr: np.ndarray) -> np.ndarray:
    """Convert neon/light text on a dark canvas into crisp dark ink on white paper for standard OCR engines."""
    h, w = image_bgr.shape[:2]
    work = (
        cv2.resize(image_bgr, (round(w * 720 / h), 720), interpolation=cv2.INTER_CUBIC)
        if 0 < h < 720
        else image_bgr
    )
    val = np.max(work, axis=2).astype(np.float32)
    bg = float(np.percentile(val, 20))
    fg = max(bg + 24.0, float(np.percentile(val, 99.5)))
    norm = np.clip((val - bg) / (fg - bg), 0.0, 1.0) ** 0.72
    inv = np.clip(255.0 - norm * 255.0, 0.0, 255.0).astype(np.uint8)
    return cv2.cvtColor(inv, cv2.COLOR_GRAY2BGR)
