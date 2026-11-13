"""Today's video engine: splits a recording into visual sections, finds the slide area of each layout, masks overlays
and captions, separates slides from speakers and screen demos, crops broadcast cards, and joins build steps."""

from __future__ import annotations

import math

from ffdrive.engines.video.interface import VideoEngine
from ffdrive.engines.video.sections.engine import SectionsEngine

DEFAULT_MIN_STRETCH_S = 3.0


def create(options: dict) -> VideoEngine:
    """Build the sections video engine. Option: `min_stretch_s` (positive number of seconds a slide stays on screen)."""
    raw = options.get("min_stretch_s", DEFAULT_MIN_STRETCH_S)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"min_stretch_s must be a positive number, got {raw!r}")
    min_stretch_s = float(raw)
    if not math.isfinite(min_stretch_s) or min_stretch_s <= 0.0:
        raise ValueError(f"min_stretch_s must be greater than 0, got {raw!r}")
    return SectionsEngine(min_stretch_s=min_stretch_s)
