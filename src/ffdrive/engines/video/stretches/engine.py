"""Today's video engine: the slide area, then the stretches of unchanging picture inside it, then one picture of each
stretch, sorted into blank, speaker or slide, with the build steps of one slide joined into the complete slide."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path

from ffdrive.core.models import ScreenKind, Sentence
from ffdrive.core.readable import span
from ffdrive.engines.ocr.interface import OcrEngine
from ffdrive.engines.video.interface import Log, Progress, Shown, VideoCapture
from ffdrive.engines.video.stretches.area import SlideArea, find_slide_area
from ffdrive.engines.video.stretches.builds import SlideCandidate, iter_merge_builds
from ffdrive.engines.video.stretches.screen import classify
from ffdrive.engines.video.stretches.stretches import Stretch, find_stretches, iter_capture, motion_share, split_long


class StretchesEngine:
    def capture(self, video: Path, *, duration_s: float, work: Path, ocr: OcrEngine, progress: Progress,
                log: Log, speech: Sequence[Sentence] = ()) -> VideoCapture:
        """Progress: the slide area is the first 5%, finding where the slides change the next 55%, the pictures the
        rest. The pictures are read one at a time as they are asked for, so memory holds a few of them. What was
        said is not needed: this engine goes by the picture alone."""
        progress(0.0, "finding the slide area")
        area = find_slide_area(video, progress=lambda f: progress(0.05 * f, "finding the slide area"))
        log("area", _area_line(area), {"box": list(area.box), "how": area.how, "share": area.share})
        stretches = split_long(find_stretches(
            video, area=area, stats_csv=work / "changes.csv",
            progress=lambda f: progress(0.05 + 0.55 * f, "finding where the slides change")))
        log("stretches", f"{len(stretches)} stretches of unchanging picture", {"stretches": len(stretches)})
        return VideoCapture(motion_share(work / "changes.csv", duration_s),
                            _shown(video, area, stretches, ocr, progress, log))


def _shown(video: Path, area: SlideArea, stretches: list[Stretch], ocr: OcrEngine, progress: Progress,
           log: Log) -> Iterator[Shown]:
    """What was on screen, in time order, one picture at a time."""

    def pictures() -> Iterator[SlideCandidate | Shown]:
        for n, cap in enumerate(iter_capture(video, stretches, area=area), start=1):
            progress(0.6 + 0.4 * n / len(stretches), f"reading picture {n} of {len(stretches)}")
            kind, clean = classify(cap.image, ocr=ocr.read)
            if kind is ScreenKind.BLANK:
                log("blank", f"{span(cap.stretch.start_s, cap.stretch.end_s)} dropped as a blank screen",
                    _times(cap.stretch))
            elif kind is ScreenKind.SPEAKER_ONLY:
                yield Shown(cap.stretch.start_s, cap.stretch.end_s, "speaker", clean)
            else:
                yield SlideCandidate(cap.stretch, clean, ocr.read(clean))

    def joined(earlier: SlideCandidate, later: SlideCandidate) -> None:
        log("joined", f"{span(earlier.stretch.start_s, earlier.stretch.end_s)} joined to the picture after it: a "
            "build step of one slide", _times(earlier.stretch) | {"next_start_s": later.stretch.start_s})

    for item in iter_merge_builds(pictures(), on_join=joined):
        if isinstance(item, SlideCandidate):
            item = Shown(item.stretch.start_s, item.stretch.end_s, "slide", item.image, item.text)
        yield item


def _area_line(area: SlideArea) -> str:
    x0, y0, x1, y1 = area.box
    where = f"slide area {x0}, {y0} to {x1}, {y1}"
    if area.how == "framed":
        return f"{where}: a framed rectangle holding {area.share:.0%} of the changes"
    if area.how == "groups":
        return f"{where}: around the changes, grown over the slide's background"
    return f"{where}: the whole picture, as almost nothing on it changes"


def _times(stretch: Stretch) -> dict:
    return {"start_s": float(stretch.start_s), "end_s": float(stretch.end_s)}
