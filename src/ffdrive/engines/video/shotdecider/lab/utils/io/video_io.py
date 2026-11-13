"""Low-overhead streaming frame sampler, batch sequential HD cropper, and probe reader."""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from pathlib import Path

# Silence benign FFmpeg H.264 reference warnings (e.g. `mmco: unref short failure`)
os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")

import cv2
import numpy as np


def _crop_frame_norm(
    frame: np.ndarray,
    crop_norm: tuple[float, float, float, float] | None,
) -> np.ndarray:
    if crop_norm is None or crop_norm == (0.0, 0.0, 1.0, 1.0):
        return frame
    h, w = frame.shape[:2]
    x0 = min(w - 16, max(0, int(round(crop_norm[0] * w))))
    y0 = min(h - 16, max(0, int(round(crop_norm[1] * h))))
    x1 = max(x0 + 16, min(w, int(round(crop_norm[2] * w))))
    y1 = max(y0 + 16, min(h, int(round(crop_norm[3] * h))))
    return frame[y0:y1, x0:x1].copy()


def _downscale_long_side(frame: np.ndarray, max_long_side_px: int | None) -> np.ndarray:
    if max_long_side_px is None or max_long_side_px <= 0:
        return frame
    h, w = frame.shape[:2]
    long_side = max(h, w)
    if long_side <= max_long_side_px:
        return frame
    scale = max_long_side_px / float(long_side)
    return cv2.resize(
        frame,
        (max(16, int(round(w * scale))), max(16, int(round(h * scale)))),
        interpolation=cv2.INTER_AREA,
    )


def iter_downscaled_video_stream(
    video_path: Path,
    *,
    sample_fps: float = 2.0,
    short_side_px: int = 288,
) -> Iterator[tuple[float, np.ndarray]]:
    """Sequentially decode `video_path` via fast frame grabbing (`cap.grab()`)
    and yield `(timestamp_s, bgr_downscaled)` at `sample_fps`.
    """
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV failed to open video: {video_path}")

    try:
        native_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if native_fps <= 1.0 or native_fps > 240.0:
            native_fps = 30.0

        step_s = 1.0 / max(0.2, sample_fps)
        next_target_s = 0.0
        frame_idx = 0

        while True:
            grabbed = cap.grab()
            if not grabbed:
                break
            curr_s = frame_idx / native_fps
            frame_idx += 1

            if curr_s + 1e-4 < next_target_s:
                continue

            ok, frame = cap.retrieve()
            if not ok or frame is None or frame.size == 0:
                continue

            h, w = frame.shape[:2]
            short_side = min(h, w)
            if short_side > short_side_px:
                scale = short_side_px / float(short_side)
                new_w = max(16, int(round(w * scale)))
                new_h = max(16, int(round(h * scale)))
                frame = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_AREA)

            yield round(curr_s, 3), frame
            while next_target_s <= curr_s + 1e-4:
                next_target_s += step_s
    finally:
        cap.release()


def extract_cropped_frames_batch(
    video_path: Path,
    timestamps_s: Sequence[float],
    *,
    crop_norm: tuple[float, float, float, float] | None = None,
    max_long_side_px: int | None = 960,
) -> dict[float, np.ndarray]:
    """Single-pass sequential frame extractor for sorted target timestamps.
    Uses fast forward `cap.grab()` for nearby frames (<4.5s apart) and `CAP_PROP_POS_MSEC`
    only across large timeline gaps—eliminating H.264 seek artifacts and saving massive I/O time.
    """
    if not timestamps_s:
        return {}

    targets = sorted({round(max(0.0, float(t)), 3) for t in timestamps_s})
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV failed to open video: {video_path}")

    results: dict[float, np.ndarray] = {}
    try:
        native_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if native_fps <= 1.0 or native_fps > 240.0:
            native_fps = 30.0

        curr_s = 0.0
        t_idx = 0
        n_targets = len(targets)

        # Jump directly if the very first target is far into the video
        if targets[0] > 5.0:
            cap.set(cv2.CAP_PROP_POS_MSEC, targets[0] * 1000.0)
            curr_s = targets[0]

        while t_idx < n_targets:
            target = targets[t_idx]
            gap_s = target - curr_s

            if gap_s > 4.5:
                cap.set(cv2.CAP_PROP_POS_MSEC, target * 1000.0)
                ok, frame = cap.read()
                if ok and frame is not None and frame.size > 0:
                    actual_ms = float(cap.get(cv2.CAP_PROP_POS_MSEC) or (target * 1000.0))
                    curr_s = actual_ms / 1000.0 if actual_ms > 0 else target
                    cropped = _crop_frame_norm(frame, crop_norm)
                    results[target] = _downscale_long_side(cropped, max_long_side_px)
                t_idx += 1
                continue

            grabbed = cap.grab()
            if not grabbed:
                break
            pos_ms = float(cap.get(cv2.CAP_PROP_POS_MSEC) or 0.0)
            curr_s = (pos_ms / 1000.0) if pos_ms > 0 else (curr_s + 1.0 / native_fps)

            if curr_s + (0.55 / native_fps) >= target:
                ok, frame = cap.retrieve()
                if ok and frame is not None and frame.size > 0:
                    cropped = _crop_frame_norm(frame, crop_norm)
                    scaled = _downscale_long_side(cropped, max_long_side_px)
                    while t_idx < n_targets and targets[t_idx] <= curr_s + (0.55 / native_fps):
                        results[targets[t_idx]] = scaled
                        t_idx += 1
    finally:
        cap.release()

    return results


def extract_frames_at_timestamps(
    video_path: Path,
    timestamps_s: Sequence[float],
    *,
    max_long_side_px: int = 960,
) -> list[tuple[float, np.ndarray]]:
    """Extract higher-resolution BGR frames at sorted target timestamps for AI probing."""
    batch = extract_cropped_frames_batch(
        video_path,
        timestamps_s,
        crop_norm=None,
        max_long_side_px=max_long_side_px,
    )
    return sorted(batch.items(), key=lambda kv: kv[0])


def read_cropped_frame_at(
    video_path: Path,
    timestamp_s: float,
    *,
    crop_norm: tuple[float, float, float, float] | None = None,
) -> np.ndarray:
    """Decode full-resolution BGR frame at `timestamp_s` and optionally crop to normalized ROI."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV failed to open video: {video_path}")
    try:
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, timestamp_s) * 1000.0)
        ok, frame = cap.read()
        if not ok or frame is None or frame.size == 0:
            raise RuntimeError(f"Failed to decode frame at {timestamp_s:.3f}s from {video_path}")
        return _crop_frame_norm(frame, crop_norm)
    finally:
        cap.release()