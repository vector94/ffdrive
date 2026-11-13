"""mint: the fast, lightweight still-frame baseline (formerly "stretches"), and the default video engine. It finds the
slide area, the stretches of unchanging picture inside it, and one picture of each, sorted into blank, speaker or
slide, with the build steps of one slide joined."""

from __future__ import annotations

from ffdrive.engines.video.interface import VideoEngine
from ffdrive.engines.video.mint.engine import StretchesEngine


def create(options: dict) -> VideoEngine:
    """Build mint. It takes no options."""
    return StretchesEngine()
