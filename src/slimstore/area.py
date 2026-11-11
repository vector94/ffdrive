"""Finding where the slides are in a recording, and the live video (such as a webcam) to ignore.

At each sample point the picture is compared with the one half a second later: live video moves within
half a second, slides almost never do. Pixels that change between sample points, and are not live video,
belong to the slides. The slide's edges are then found by growing out over the slide's own background.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from slimstore.faces import haar_faces

ANALYSIS_WIDTH = 640
PIXEL_DELTA = 40  # grey levels: a pixel has changed when it differs by more than this
LIVE_MIN_POINTS = 3  # a pixel moving within 0.5 s at this many points is live video
LIVE_WIDEN = 8  # pixels, at analysis size
JOIN_DISTANCE = 10  # pixels, at analysis size: changes this close belong to the same group
MIN_SLIDE_SHARE = 0.001  # below this share of changing pixels, the slide area is the whole picture
BG_TOLERANCE = 16  # grey levels
BG_SHARE = 0.9  # share of a row or column that must look like the slide's background to grow over it
POINT_GAP_S = 0.5


@dataclass(eq=False)
class SlideArea:
    box: tuple[int, int, int, int]  # x0, y0, x1, y1 in full-size pixels; x1 and y1 exclusive
    ignore: np.ndarray | None  # boolean mask the size of the box, true over live video


def find_slide_area(video: Path, *, points: int = 30, face_boxes=haar_faces) -> SlideArea:
    """Sample the recording and find its slide area."""
    cap = cv2.VideoCapture(str(video))
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        duration = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
        span = max(duration - 1.0, 0.0)
        samples = []
        for i in range(points):
            t = (i + 0.5) * span / points
            a, b = _read_at(cap, t), _read_at(cap, t + POINT_GAP_S)
            if a is not None and b is not None:
                samples.append((a, b))
    finally:
        cap.release()
    if not samples:
        raise ValueError(f"no pictures could be read from {video}")
    return slide_area_from_samples(samples, face_boxes=face_boxes)


def slide_area_from_samples(samples: list[tuple[np.ndarray, np.ndarray]], *, face_boxes=haar_faces) -> SlideArea:
    """Each sample is (picture at a point, picture 0.5 s later), as full-size BGR pictures."""
    full_h, full_w = samples[0][0].shape[:2]
    scale = ANALYSIS_WIDTH / full_w
    size = (ANALYSIS_WIDTH, round(full_h * scale))
    a_small = [_grey_small(a, size) for a, _ in samples]
    b_small = [_grey_small(b, size) for _, b in samples]

    moving = sum((np.abs(a.astype(np.int16) - b) > PIXEL_DELTA).astype(np.int32) for a, b in zip(a_small, b_small))
    live = moving >= LIVE_MIN_POINTS
    face_counts = np.zeros(size[::-1], np.int32)
    for a, _ in samples:
        seen = np.zeros(size[::-1], bool)
        for x, y, w, h in face_boxes(a):
            seen[round(y * scale):round((y + h) * scale), round(x * scale):round((x + w) * scale)] = True
        face_counts += seen
    live |= face_counts >= LIVE_MIN_POINTS
    if live.any():
        live = cv2.dilate(live.astype(np.uint8), np.ones((2 * LIVE_WIDEN + 1,) * 2, np.uint8)) > 0

    changed = np.zeros(size[::-1], bool)
    for prev, nxt in zip(a_small, a_small[1:]):
        changed |= np.abs(prev.astype(np.int16) - nxt) > PIXEL_DELTA
    slide = changed & ~live

    if slide.mean() < MIN_SLIDE_SHARE:
        return SlideArea((0, 0, full_w, full_h), _scaled_mask(live, (0, 0, full_w, full_h), scale))

    x0, y0, x1, y1 = _main_group_box(slide)
    median = np.median(np.stack(a_small), axis=0).astype(np.uint8)
    x0, y0, x1, y1 = _grow_over_background(median, live, (x0, y0, x1, y1))

    box = (round(x0 / scale), round(y0 / scale), min(full_w, round(x1 / scale)), min(full_h, round(y1 / scale)))
    return SlideArea(box, _scaled_mask(live, box, scale))


def _main_group_box(slide: np.ndarray) -> tuple[int, int, int, int]:
    """Bounding box of the largest group of changing pixels, so a small notice elsewhere does not stretch it."""
    joined = cv2.dilate(slide.astype(np.uint8), np.ones((2 * JOIN_DISTANCE + 1,) * 2, np.uint8))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(joined)
    largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    ys, xs = np.nonzero(slide & (labels == largest))
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def _grow_over_background(median: np.ndarray, live: np.ndarray, box: tuple[int, int, int, int]):
    x0, y0, x1, y1 = box
    h, w = median.shape
    inside = median[y0:y1, x0:x1][~live[y0:y1, x0:x1]]
    bg = int(np.bincount(inside.ravel(), minlength=256).argmax()) if inside.size else 255
    looks_like_bg = (np.abs(median.astype(np.int16) - bg) <= BG_TOLERANCE) | live

    def ok(line: np.ndarray) -> bool:
        return line.size > 0 and line.mean() >= BG_SHARE

    grown = True
    while grown:
        grown = False
        while x0 > 0 and ok(looks_like_bg[y0:y1, x0 - 1]):
            x0 -= 1; grown = True
        while x1 < w and ok(looks_like_bg[y0:y1, x1]):
            x1 += 1; grown = True
        while y0 > 0 and ok(looks_like_bg[y0 - 1, x0:x1]):
            y0 -= 1; grown = True
        while y1 < h and ok(looks_like_bg[y1, x0:x1]):
            y1 += 1; grown = True
    return x0, y0, x1, y1


def _scaled_mask(live: np.ndarray, box: tuple[int, int, int, int], scale: float) -> np.ndarray | None:
    if not live.any():
        return None
    full_h = round(live.shape[0] / scale)
    full_w = round(live.shape[1] / scale)
    big = cv2.resize(live.astype(np.uint8), (full_w, full_h), interpolation=cv2.INTER_NEAREST) > 0
    x0, y0, x1, y1 = box
    mask = big[y0:y1, x0:x1]
    return mask if mask.any() else None


def _grey_small(image_bgr: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    return cv2.resize(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY), size, interpolation=cv2.INTER_AREA)


def _read_at(cap: cv2.VideoCapture, t: float) -> np.ndarray | None:
    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
    ok, frame = cap.read()
    return frame if ok else None
