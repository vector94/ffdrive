"""Today's video engine: the slide area, the stretches of unchanging picture inside it, one picture of each, sorted
into blank, speaker or slide, with the build steps of one slide joined."""

from __future__ import annotations

from ffdrive.engines.video.interface import VideoEngine
from ffdrive.engines.video.stretches.engine import StretchesEngine


def create(options: dict) -> VideoEngine:
    """Today's video engine. It takes no options."""
    return StretchesEngine()
