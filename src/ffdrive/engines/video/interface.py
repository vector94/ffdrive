"""Finding what a recording showed, and when: what every video engine does.

An engine looks at a recording and hands back each settled state on screen, in time order: a slide, with its picture
and its words if it read them, or the speaker with no slide. It drops blank screens and joins the build steps of one
slide. Everything after that is shared, whichever engine ran: matching each slide to the known decks and PDFs, the
speaker's pictures, the time spans, linking what was said, the package.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

import numpy as np

from ffdrive.core.models import Sentence
from ffdrive.engines.ocr.interface import OcrEngine

MOTION_WARNING_SHARE = 0.40  # from this share of a recording in continuous motion, its slides alone may miss it

Progress = Callable[[float, str], None]  # progress(fraction of the whole step, from 0 to 1, what it is doing)
Log = Callable[[str, str, dict], None]  # log(event, message, data): one decision, for the Check tab


@dataclass(frozen=True, eq=False)
class Shown:
    """One settled state on screen."""

    start_s: float
    end_s: float
    kind: Literal["slide", "speaker"]
    picture: np.ndarray  # BGR, full size: what was on screen, such as the slide area without black borders
    text: str | None = None  # its words, if the engine read them; else they are read after


@dataclass(frozen=True, eq=False)
class VideoCapture:
    motion_share: float  # the share of the recording in continuous motion, from 0 to 1
    shown: Iterator[Shown]  # in time order, one picture at a time, so memory stays small however long it is


class VideoEngine(Protocol):
    def capture(self, video: Path, *, duration_s: float, work: Path, ocr: OcrEngine, progress: Progress,
                log: Log, speech: Sequence[Sentence] = ()) -> VideoCapture:
        """Find what `video` showed. `work` is a folder of its own to write in; `ocr` reads words when needed;
        `speech` is what was said, in time order, when ffdrive has it: an engine may use it or leave it."""
        ...
