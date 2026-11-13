"""Joining the build steps of one slide: a slide whose points appear one at a time shows as several pictures, each
with more on it. They are one slide, from the first step's start to the last step's end, with the last picture."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

import cv2
import numpy as np

from ffdrive.core.words import words_of
from ffdrive.engines.video.interface import Shown
from ffdrive.engines.video.stretches.stretches import PIXEL_DELTA, Stretch

BUILD_GAP_S = 0.5  # a build step is followed by the next step within this many seconds
STILL_SHOWN_SHARE = 0.9  # a build step keeps at least this share of what the earlier step showed


@dataclass(eq=False)
class SlideCandidate:
    stretch: Stretch
    image: np.ndarray
    text: str


def _is_build_step(earlier: SlideCandidate, later: SlideCandidate) -> bool:
    """The later picture is the earlier one with more points shown: its words contain the earlier words."""
    if abs(later.stretch.start_s - earlier.stretch.end_s) > BUILD_GAP_S:
        return False
    we, wl = Counter(words_of(earlier.text)), Counter(words_of(later.text))
    if not we:  # a picture with no text could be a chart; never fold it away
        return False
    return we.total() < wl.total() and not (we - wl) and _still_shown(earlier.image, later.image)


def _still_shown(earlier: np.ndarray, later: np.ndarray) -> bool:
    """Whether the later picture still shows what was drawn on the earlier one, as a build step does.
    A chart followed by a slide that repeats its title is no build step: the chart is gone."""
    if earlier.shape != later.shape:
        return False
    a = cv2.cvtColor(earlier, cv2.COLOR_BGR2GRAY).astype(np.int16)
    b = cv2.cvtColor(later, cv2.COLOR_BGR2GRAY).astype(np.int16)
    drawn = np.abs(a - int(np.median(a))) > PIXEL_DELTA
    if not drawn.any():
        return True
    kept = drawn & (np.abs(a - b) <= PIXEL_DELTA)
    return kept.sum() >= STILL_SHOWN_SHARE * drawn.sum()


def merge_builds(candidates: list[SlideCandidate]) -> list[SlideCandidate]:
    """Join each run of build steps into its complete slide, from the first step's start to the last step's end."""
    return list(iter_merge_builds(candidates))


def iter_merge_builds(pictures: Iterable[SlideCandidate | Shown],
                      on_join: Callable[[SlideCandidate, SlideCandidate], None] | None = None,
                      ) -> Iterator[SlideCandidate | Shown]:
    """The same, one picture at a time and in time order: each slide is given out as soon as what comes after it
    shows it is complete. Anything that is not a slide, such as a speaker, waits behind the slide held; once it ends
    more than BUILD_GAP_S after that slide, nothing later can be a build step of it, so both are given out and memory
    holds a few pictures. `on_join(earlier, later)` is told of each build step joined to the step after it."""
    held: SlideCandidate | None = None
    waiting: list[Shown] = []
    for item in pictures:
        if isinstance(item, SlideCandidate):
            if held is not None and _is_build_step(held, item):
                if on_join is not None:
                    on_join(held, item)
                item = SlideCandidate(Stretch(held.stretch.start_s, item.stretch.end_s, item.stretch.picture_s),
                                      item.image, item.text)
            elif held is not None:
                yield held
                yield from waiting
                waiting = []
            held = item
        elif held is None:
            yield item
        else:
            waiting.append(item)
            if item.end_s - held.stretch.end_s > BUILD_GAP_S:
                yield held
                yield from waiting
                held, waiting = None, []
    if held is not None:
        yield held
    yield from waiting
