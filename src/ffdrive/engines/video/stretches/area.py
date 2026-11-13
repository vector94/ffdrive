"""Finding where the slides are in a recording, and the live video (such as a webcam) to ignore.

At each sample point the picture is compared with the one half a second later: live video moves within
half a second, slides almost never do. Pixels that change between sample points, and are not live video,
belong to the slides. The slide's edges are then found by growing out over the slide's own background.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import cv2
import numpy as np

from ffdrive.engines.video.stretches.faces import haar_faces

ANALYSIS_WIDTH = 640
PIXEL_DELTA = 40  # grey levels: a pixel has changed when it differs by more than this
# A pixel is live video when, at this many points, it moved within 0.5 s to something the next point no
# longer shows. Live video keeps changing; a slide transition caught in those 0.5 s stays changed, so it
# does not count, and the slide's own pixels are never ignored. A face seen at this many points is live too.
LIVE_MIN_POINTS = 3
LIVE_WIDEN = 8  # pixels, at analysis size
JOIN_DISTANCE = 10  # pixels, at analysis size: changes this close belong to the same group
MIN_GROUP_SHARE = 0.05  # groups of changes at least this share of the largest group belong to the slides
# A slide framed by something else on screen (PowerPoint's editing view, a meeting window, black bars) is a
# rectangle of a slide's proportions whose border shows at almost every sample point:
SLIDE_PROPORTIONS = (1.2, 1.9)  # width / height: 4:3 is 1.33, 16:10 is 1.6, 16:9 is 1.78
MIN_FRAME_SHARE = 0.15  # it covers at least this share of the picture
BORDER_PERSISTS = 0.9  # its border is an edge at this share of the points or more
BORDER_COVERED = 0.7  # along at least this share of its length
MIN_CONTENT_SHARE = 0.25  # it holds at least this share of the content changes; the smallest such rectangle wins
EDGE_LOW, EDGE_HIGH = 20, 60  # Canny thresholds: a white slide on PowerPoint's light grey is about 25 levels
# Between two points where more than this share of the picture changed (a black waiting screen, a switch of
# view), nearly everything differs; such pairs say nothing about where the slide is, so the frame test skips them.
SCENE_CHANGE = 0.5
MIN_SLIDE_SHARE = 0.001  # below this share of changing pixels, the slide area is the whole picture
BG_TOLERANCE = 16  # grey levels
BG_SHARE = 0.9  # share of a row or column that must look like the slide's background to grow over it
POINT_GAP_S = 0.5


@dataclass(eq=False)
class SlideArea:
    box: tuple[int, int, int, int]  # x0, y0, x1, y1 in full-size pixels; x1 and y1 exclusive
    ignore: np.ndarray | None  # boolean mask the size of the box, true over live video
    # How the box was found, for the processing log: a rectangle framing the slide, the groups of changes grown over
    # the slide's background, or the whole picture when almost nothing changes. None for a box given by hand.
    how: Literal["framed", "groups", "whole picture"] | None = None
    share: float | None = None  # for "framed": the share of the content changes inside the box


@dataclass(eq=False)
class _Point:
    """One sample point, shrunk to analysis size as soon as it is read."""
    a: np.ndarray  # grey picture at the point
    b: np.ndarray  # grey picture 0.5 s later
    faces: np.ndarray  # where faces were seen in the first picture


def find_slide_area(video: Path, *, points: int = 30, face_boxes=haar_faces,
                    progress: Callable[[float], None] | None = None) -> SlideArea:
    """Sample the recording and find its slide area. `progress` gets the share of points read."""
    cap = cv2.VideoCapture(str(video))
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        duration = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
        span = max(duration - 1.0, 0.0)
        reduced, full_size = [], None
        for i in range(points):
            t = (i + 0.5) * span / points
            a, b = _read_at(cap, t), _read_at(cap, t + POINT_GAP_S)
            if a is not None and b is not None:
                full_size = a.shape[1], a.shape[0]
                reduced.append(_reduce(a, b, face_boxes))  # keeps 60 full-size pictures out of memory
            if progress is not None:
                progress((i + 1) / points)
    finally:
        cap.release()
    if not reduced:
        raise ValueError(f"no pictures could be read from {video}")
    return _area_of(reduced, full_size)


def slide_area_from_samples(samples: list[tuple[np.ndarray, np.ndarray]], *, face_boxes=haar_faces) -> SlideArea:
    """Each sample is (picture at a point, picture 0.5 s later), as full-size BGR pictures."""
    full_h, full_w = samples[0][0].shape[:2]
    return _area_of([_reduce(a, b, face_boxes) for a, b in samples], (full_w, full_h))


def _reduce(a: np.ndarray, b: np.ndarray, face_boxes) -> _Point:
    full_h, full_w = a.shape[:2]
    scale = ANALYSIS_WIDTH / full_w
    size = (ANALYSIS_WIDTH, round(full_h * scale))
    faces = np.zeros(size[::-1], bool)
    for x, y, w, h in face_boxes(a):
        faces[round(y * scale):round((y + h) * scale), round(x * scale):round((x + w) * scale)] = True
    return _Point(_grey_small(a, size), _grey_small(b, size), faces)


def _area_of(points: list[_Point], full_size: tuple[int, int]) -> SlideArea:
    full_w, full_h = full_size
    scale = ANALYSIS_WIDTH / full_w
    size = points[0].a.shape[::-1]
    a_small = [p.a for p in points]

    moving = np.zeros(size[::-1], np.int32)
    for p, q in zip(points, points[1:]):
        moving += _differs(p.a, p.b) & _differs(p.b, q.a)  # moved, and did not stay
    faces = np.zeros(size[::-1], np.int32)
    for p in points:
        faces += p.faces
    live = (moving >= LIVE_MIN_POINTS) | (faces >= LIVE_MIN_POINTS)
    if live.any():
        live = cv2.dilate(live.astype(np.uint8), np.ones((2 * LIVE_WIDEN + 1,) * 2, np.uint8)) > 0

    changed = np.zeros(size[::-1], bool)
    steady_pairs = []  # pairs of neighbouring points that are not a scene change
    for n, (prev, nxt) in enumerate(zip(a_small, a_small[1:])):
        pair = _differs(prev, nxt)
        changed |= pair
        if pair.mean() <= SCENE_CHANGE:
            steady_pairs.append(n)
    slide = changed & ~live

    if slide.mean() < MIN_SLIDE_SHARE:
        return SlideArea((0, 0, full_w, full_h), _scaled_mask(live, (0, 0, full_w, full_h), scale), "whole picture")

    framed = _framed_slide(a_small, steady_pairs, live)
    if framed is not None:
        (x0, y0, x1, y1), share = framed
        how = "framed"
    else:  # nothing frames the slide: take every sizeable group of changes and grow over the background
        x0, y0, x1, y1 = _slide_groups_box(slide)
        median = np.median(np.stack(a_small), axis=0).astype(np.uint8)
        x0, y0, x1, y1 = _grow_over_background(median, live, (x0, y0, x1, y1))
        how, share = "groups", None

    box = (round(x0 / scale), round(y0 / scale), min(full_w, round(x1 / scale)), min(full_h, round(y1 / scale)))
    return SlideArea(box, _scaled_mask(live, box, scale), how, share)


def _framed_slide(pictures: list[np.ndarray], steady_pairs: list[int],
                  live: np.ndarray) -> tuple[tuple[int, int, int, int], float] | None:
    """The slide's rectangle when something frames it, with the share of the content changes inside it; or None.

    Candidates are rectangles of a slide's proportions, at least 15% of the picture, whose border is an
    edge at almost every sample point: the slide in PowerPoint's editing view, inside a meeting window or
    between black bars, but also that editing view or window itself, and the whole picture. They sit inside
    one another, and the slide is the smallest that still holds a real share of the content changes.

    Content changes are edges (text, lines, pictures) that differ between neighbouring points. Counting
    edges rather than pixels keeps a solid block, such as a webcam tile appearing, from weighing more than
    a slide's new text. The frame of the picture counts as an edge, so a slide that fills the screen, or
    touches its top and bottom, is found too. A slide template with a framed box on every slide would be
    taken for the slide; that has not been seen yet.
    """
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
        edge = np.concatenate([border[y, x:x + cw], border[y + ch - 1, x:x + cw],
                               border[y:y + ch, x], border[y:y + ch, x + cw - 1]])
        inside = int(content[y:y + ch, x:x + cw].sum())
        if edge.mean() < BORDER_COVERED or inside < MIN_CONTENT_SHARE * total:
            continue
        if best is None or cw * ch < best[0]:
            best = (cw * ch, (x, y, x + cw, y + ch), inside / total)
    if best is None:
        return None
    x0, y0, x1, y1 = best[1]  # a rectangle within 2 pixels of the picture's edge reaches the edge
    return (0 if x0 <= 2 else x0, 0 if y0 <= 2 else y0, w if x1 >= w - 2 else x1, h if y1 >= h - 2 else y1), best[2]


def _slide_groups_box(slide: np.ndarray) -> tuple[int, int, int, int]:
    """Bounding box of every sizeable group of changing pixels. A slide's title and its body text are often
    separate groups and both belong in; a small notice elsewhere, such as "Connecting...", is left out."""
    joined = cv2.dilate(slide.astype(np.uint8), np.ones((2 * JOIN_DISTANCE + 1,) * 2, np.uint8))
    count, labels = cv2.connectedComponents(joined)
    sizes = np.bincount(labels[slide], minlength=count)  # changing pixels in each group
    sizes[0] = 0
    keep = sizes >= MIN_GROUP_SHARE * sizes.max()
    ys, xs = np.nonzero(slide & keep[labels])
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


def _differs(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return np.abs(a.astype(np.int16) - b) > PIXEL_DELTA


def _grey_small(image_bgr: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    return cv2.resize(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY), size, interpolation=cv2.INTER_AREA)


def _read_at(cap: cv2.VideoCapture, t: float) -> np.ndarray | None:
    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
    ok, frame = cap.read()
    return frame if ok else None
