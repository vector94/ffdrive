"""Step 3, pass 1: find the stretches where the slide stays the same, and take one picture of each.

PySceneDetect reads the recording and keeps the timing. The "has it changed?" test is ours: PySceneDetect's
built-in detectors average the change over the whole picture, which hardly moves when a few characters change
on a white slide. Ours counts changed pixels. A false change is cheap (pass 3 merges identical neighbours
again); a missed change loses a slide.
"""

from __future__ import annotations

import csv
import logging
import sys
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

# PySceneDetect loads its optional PyAV backend whenever PyAV is installed (faster-whisper needs it), and that
# puts PyAV's copy of ffmpeg's libraries next to OpenCV's. We only use the OpenCV backend, so PyAV is hidden
# while PySceneDetect loads. faster-whisper uses PyAV in its own process (see transcribe_isolated).
_hide_pyav = "av" not in sys.modules
if _hide_pyav:
    sys.modules["av"] = None  # makes "import av" fail, so PySceneDetect skips that backend
try:
    from scenedetect import FrameTimecode, SceneDetector, SceneManager, open_video
finally:
    if _hide_pyav:
        del sys.modules["av"]

from slimstore.area import SlideArea

ANALYSIS_WIDTH = 640
PIXEL_DELTA = 40  # grey levels: a pixel has changed when it differs by more than this
MIN_CHANGED_PIXELS = 20  # the picture has changed when at least this many pixels changed


@dataclass(frozen=True)
class Stretch:
    start_s: float
    end_s: float


@dataclass(eq=False)
class Capture:
    stretch: Stretch
    image: np.ndarray  # BGR, cut to the slide area when one was given


def changed_pixels(a: np.ndarray, b: np.ndarray, ignore: np.ndarray | None = None) -> int:
    diff = np.abs(a.astype(np.int16) - b) > PIXEL_DELTA
    if ignore is not None:
        diff &= ~ignore
    return int(np.count_nonzero(diff))


def changed(a: np.ndarray, b: np.ndarray, ignore: np.ndarray | None = None) -> bool:
    """Whether two grey pictures of the same size differ, leaving out pixels where `ignore` is true."""
    return changed_pixels(a, b, ignore) >= MIN_CHANGED_PIXELS


class SlideChangeDetector(SceneDetector):
    """Reports a cut where a changed picture appeared, once it has stayed the same for `min_stretch_s`."""

    def __init__(self, min_stretch_s: float = 3.0, ignore: np.ndarray | None = None):
        super().__init__()
        self.min_stretch_s = min_stretch_s
        self._ignore_full = ignore
        self._ignore: np.ndarray | None = None
        self._ref: np.ndarray | None = None
        self._cand: np.ndarray | None = None
        self._since: FrameTimecode | None = None
        self._fps = 25.0
        self.stats: list[tuple[float, int]] = []

    @property
    def event_buffer_length(self) -> int:
        return int(self.min_stretch_s * self._fps) + 1

    def get_metrics(self) -> list[str]:
        return ["changed_pixels"]

    def process_frame(self, timecode: FrameTimecode, frame_img: np.ndarray) -> list[FrameTimecode]:
        self._fps = float(timecode.frame_rate) or self._fps
        frame = self._small_grey(frame_img)
        now = timecode.seconds
        if self._ref is None:
            self._ref = frame
            self.stats.append((now, 0))
            return []
        count = changed_pixels(frame, self._ref, self._ignore)
        self.stats.append((now, count))
        if count < MIN_CHANGED_PIXELS:
            self._cand = None  # same slide, or back to it
            return []
        if self._cand is None or changed(frame, self._cand, self._ignore):
            self._cand, self._since = frame, timecode
            return []
        if now - self._since.seconds >= self.min_stretch_s:
            self._ref, self._cand = self._cand, None
            return [self._since]
        return []

    def _small_grey(self, frame_img: np.ndarray) -> np.ndarray:
        h, w = frame_img.shape[:2]
        size = (ANALYSIS_WIDTH, max(1, round(h * ANALYSIS_WIDTH / w)))
        if self._ignore is None and self._ignore_full is not None:
            self._ignore = cv2.resize(self._ignore_full.astype(np.uint8), size, interpolation=cv2.INTER_NEAREST) > 0
        return cv2.resize(cv2.cvtColor(frame_img, cv2.COLOR_BGR2GRAY), size, interpolation=cv2.INTER_AREA)


def _drop_false_crop_warning(record: logging.LogRecord) -> bool:
    """PySceneDetect 0.7.3 compares its one-past-the-end crop with the frame size, so a crop that reaches
    the right or bottom edge warns "crop ends outside of video boundary" although the cut itself is right."""
    return "crop ends outside of video boundary" not in record.getMessage()


def find_stretches(video: Path, *, area: SlideArea | None = None, min_stretch_s: float = 3.0,
                   stats_csv: Path | None = None) -> list[Stretch]:
    """Every stretch of the recording where the slide stays the same, in order."""
    stream = open_video(str(video))
    manager = SceneManager()
    manager.auto_downscale = False
    manager.downscale = 1
    if area is not None:
        x0, y0, x1, y1 = area.box
        manager.crop = (x0, y0, x1 - 1, y1 - 1)  # PySceneDetect's crop is inclusive
    detector = SlideChangeDetector(min_stretch_s, area.ignore if area is not None else None)
    manager.add_detector(detector)
    log = logging.getLogger("pyscenedetect")
    log.addFilter(_drop_false_crop_warning)
    try:
        manager.detect_scenes(video=stream)  # never frame_skip: a briefly shown slide could be missed
    finally:
        log.removeFilter(_drop_false_crop_warning)
    scenes = manager.get_scene_list(start_in_scene=True)

    if stats_csv is not None:
        stats_csv.parent.mkdir(parents=True, exist_ok=True)
        with stats_csv.open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["time_s", "changed_pixels"])
            writer.writerows((f"{t:.3f}", n) for t, n in detector.stats)

    return [Stretch(start.seconds, end.seconds) for start, end in scenes]


def split_long(stretches: list[Stretch], every_s: float = 120.0) -> list[Stretch]:
    """Cut long stretches into pieces, so a whiteboard drawn slowly is checked again every `every_s` seconds."""
    out = []
    for s in stretches:
        start = s.start_s
        while s.end_s - start > every_s:
            out.append(Stretch(start, start + every_s))
            start += every_s
        out.append(Stretch(start, s.end_s))
    return out


def capture(video: Path, stretches: list[Stretch], *, area: SlideArea | None = None,
            before_end_s: float = 0.5) -> list[Capture]:
    """One full-size picture per stretch, taken shortly before it ends, kept in memory only."""
    stream = open_video(str(video))
    captures = []
    for s in stretches:
        for t in (max(s.start_s, s.end_s - before_end_s), max(s.start_s, s.end_s - 1.0), s.start_s):
            stream.seek(t)
            frame = stream.read()
            if frame is not False and frame is not None:
                if area is not None:
                    x0, y0, x1, y1 = area.box
                    frame = frame[y0:y1, x0:x1].copy()
                captures.append(Capture(s, frame))
                break
    return captures
