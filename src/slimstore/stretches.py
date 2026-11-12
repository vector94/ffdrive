"""Step 3, pass 1: find the stretches where the slide stays the same, and take one picture of each.

PySceneDetect reads the recording and keeps the timing. The "has it changed?" test is ours: PySceneDetect's
built-in detectors average the change over the whole picture, which hardly moves when a few characters change
on a white slide. Ours counts changed pixels. A false change is cheap (pass 3 merges identical neighbours
again); a missed change loses a slide.
"""

from __future__ import annotations

import csv
import logging
import subprocess
import sys
from collections.abc import Callable, Iterator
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
MOTION_PIXELS = 3 * MIN_CHANGED_PIXELS  # a second moves when every picture in it differs this much from the slide
MOTION_RUN_S = 5  # only a run of this many moving seconds is continuous motion; a slide change takes about 3
MOTION_WARNING_SHARE = 0.40  # from this share of the video in continuous motion, the slides alone may miss it


@dataclass(frozen=True)
class Stretch:
    start_s: float
    end_s: float
    picture_s: float | None = None  # when this stretch's own picture was last seen; None: just before the end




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
    """Reports a cut where a changed picture appeared, once it has stayed the same for `min_stretch_s`.

    It also remembers when each stretch's own picture was last seen, so the picture is taken from the
    stretch itself and not from a picture shown for less than `min_stretch_s` before the next one.
    """

    def __init__(self, min_stretch_s: float = 3.0, ignore: np.ndarray | None = None):
        super().__init__()
        self.min_stretch_s = min_stretch_s
        self._ignore_full = ignore
        self._ignore: np.ndarray | None = None
        self._ref: np.ndarray | None = None
        self._ref_seen_s = 0.0  # newest frame that matched the reference picture
        self._cand: np.ndarray | None = None
        self._cand_seen_s = 0.0  # newest frame that matched the candidate
        self._since: FrameTimecode | None = None
        self.end_s: float | None = None  # where the video ends, when known
        self.on_progress: Callable[[float], None] | None = None  # gets the share of the video read so far
        self._reported = 0.0
        self.seen_before_cut: dict[int, float] = {}  # cut frame number -> when the picture before it was last seen
        self.last_seen_s: float | None = None  # the same for the last stretch, after post_process
        self.stats: list[tuple[float, int]] = []

    @property
    def event_buffer_length(self) -> int:
        return 0  # cuts come up to min_stretch_s late, but no frames have to be kept for them

    def get_metrics(self) -> list[str]:
        return ["changed_pixels"]

    def process_frame(self, timecode: FrameTimecode, frame_img: np.ndarray) -> list[FrameTimecode]:
        frame = self._small_grey(frame_img)
        now = timecode.seconds
        if self.on_progress is not None and self.end_s:
            share = min(1.0, now / self.end_s)
            if share >= self._reported + 0.01:  # at most about a hundred calls
                self._reported = share
                self.on_progress(share)
        if self._ref is None:
            self._ref, self._ref_seen_s = frame, now
            self.stats.append((now, 0))
            return []
        cuts = []
        # Some screen recorders write a frame only when the screen changes, so no frame arrives while a
        # picture stays. A candidate that lasted long enough is confirmed when a different picture arrives.
        if (self._cand is not None and now - self._since.seconds >= self.min_stretch_s
                and changed(frame, self._cand, self._ignore)):
            cuts.append(self._confirm())
        count = changed_pixels(frame, self._ref, self._ignore)
        self.stats.append((now, count))
        if count < MIN_CHANGED_PIXELS:
            self._cand, self._ref_seen_s = None, now  # same slide, or back to it
        elif self._cand is None or changed(frame, self._cand, self._ignore):
            self._cand, self._since, self._cand_seen_s = frame, timecode, now
        else:
            self._cand_seen_s = now
            if now - self._since.seconds >= self.min_stretch_s:
                cuts.append(self._confirm())
        return cuts

    def post_process(self, timecode: FrameTimecode) -> list[FrameTimecode]:
        end = max(timecode.seconds, self.end_s or 0.0)
        cuts = []
        if self._cand is not None and end - self._since.seconds >= self.min_stretch_s:
            cuts.append(self._confirm())
        self.last_seen_s = self._ref_seen_s
        return cuts

    def _confirm(self) -> FrameTimecode:
        """The candidate becomes the reference picture; the cut is where it first appeared."""
        cut = self._since
        self.seen_before_cut[cut.frame_num] = self._ref_seen_s
        self._ref, self._ref_seen_s, self._cand = self._cand, self._cand_seen_s, None
        return cut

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
                   stats_csv: Path | None = None, progress: Callable[[float], None] | None = None) -> list[Stretch]:
    """Every stretch of the recording where the slide stays the same, in order.
    `progress` gets the share of the video read so far."""
    stream = open_video(str(video))
    manager = SceneManager()
    manager.auto_downscale = False
    manager.downscale = 1
    if area is not None:
        x0, y0, x1, y1 = area.box
        manager.crop = (x0, y0, x1 - 1, y1 - 1)  # PySceneDetect's crop is inclusive
    detector = SlideChangeDetector(min_stretch_s, area.ignore if area is not None else None)
    detector.end_s = stream.duration.seconds if stream.duration is not None else None
    detector.on_progress = progress
    manager.add_detector(detector)
    log = logging.getLogger("pyscenedetect")
    log.addFilter(_drop_false_crop_warning)
    try:
        manager.detect_scenes(video=stream)  # never frame_skip: a briefly shown slide could be missed
    finally:
        log.removeFilter(_drop_false_crop_warning)
    scenes = manager.get_scene_list(start_in_scene=True)
    if progress is not None:
        progress(1.0)

    if stats_csv is not None:
        stats_csv.parent.mkdir(parents=True, exist_ok=True)
        with stats_csv.open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["time_s", "changed_pixels"])
            writer.writerows((f"{t:.3f}", n) for t, n in detector.stats)

    last = len(scenes) - 1
    return [Stretch(start.seconds, end.seconds,
                    detector.last_seen_s if i == last else detector.seen_before_cut.get(end.frame_num))
            for i, (start, end) in enumerate(scenes)]


def motion_share(changes_csv: Path, duration_s: float) -> float:
    """The share of a recording in continuous motion, such as a screen demo, a scrolling terminal or a turning model.

    Reads the change record find_stretches writes: for each picture, how many pixels differ from the slide on
    screen. A second moves when every picture in it differs by at least MOTION_PIXELS; only runs of at least
    MOTION_RUN_S moving seconds count. 0.0 when the record is missing or the length unknown.
    """
    if duration_s <= 0 or not changes_csv.is_file():
        return 0.0
    least: dict[int, int] = {}  # each second: the smallest change of the pictures in it
    with changes_csv.open(newline="") as f:
        for row in csv.DictReader(f):
            second = int(float(row["time_s"]))
            least[second] = min(least.get(second, int(row["changed_pixels"])), int(row["changed_pixels"]))
    moving = sorted(second for second, count in least.items() if count >= MOTION_PIXELS)
    in_runs, run = 0, []
    for second in moving + [None]:
        if run and (second is None or second != run[-1] + 1):
            in_runs += len(run) if len(run) >= MOTION_RUN_S else 0
            run = []
        if second is not None:
            run.append(second)
    return min(1.0, in_runs / duration_s)


def split_long(stretches: list[Stretch], every_s: float = 120.0) -> list[Stretch]:
    """Cut long stretches into pieces, so a whiteboard drawn slowly is checked again every `every_s` seconds."""
    out = []
    for s in stretches:
        start = s.start_s
        while s.end_s - start > every_s:
            out.append(Stretch(start, start + every_s))
            start += every_s
        out.append(Stretch(start, s.end_s, s.picture_s))
    return out


def capture(video: Path, stretches: list[Stretch], *, area: SlideArea | None = None,
            before_end_s: float = 0.5) -> list[Capture]:
    """One full-size picture per stretch, kept in memory only."""
    return list(iter_capture(video, stretches, area=area, before_end_s=before_end_s))


def iter_capture(video: Path, stretches: list[Stretch], *, area: SlideArea | None = None,
                 before_end_s: float = 0.5) -> Iterator[Capture]:
    """One picture per stretch, one at a time: taken `before_end_s` before the stretch's own picture was
    last seen (or before the stretch ends), falling back to that moment and then to the stretch's start."""
    for s in stretches:
        seen = s.picture_s if s.picture_s is not None else s.end_s
        for t in dict.fromkeys((max(s.start_s, seen - before_end_s), max(s.start_s, seen - 0.001), s.start_s)):
            frame = _picture_at(video, t)
            if frame is not None:
                if area is not None:
                    x0, y0, x1, y1 = area.box
                    frame = frame[y0:y1, x0:x1].copy()
                yield Capture(s, frame)
                break


def _picture_at(video: Path, t: float) -> np.ndarray | None:
    """The first frame at or after `t` seconds, with ffmpeg's exact seeking. PySceneDetect's seek works out
    a frame number from the average frame rate, which lands on the wrong picture in variable-rate videos."""
    out = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
                          "-f", "image2pipe", "-c:v", "bmp", "-"], capture_output=True).stdout
    if not out:
        return None
    return cv2.imdecode(np.frombuffer(out, np.uint8), cv2.IMREAD_COLOR)
