"""ginger: the multi-layout, PiP and overlay-aware CV engine (formerly "sections"). It splits a recording into visual
sections, finds the slide area of each layout, masks overlays and captions, separates slides from speakers and screen
demos, crops broadcast cards, and joins build steps."""

from __future__ import annotations

import math

from ffdrive.engines.video.interface import VideoEngine
from ffdrive.engines.video.ginger.engine import SectionsEngine

DEFAULT_TIMELINE_FPS = 2.0
DEFAULT_TIMELINE_WIDTH = 640
DEFAULT_MIN_STRETCH_S = 3.0
DEFAULT_MIN_SUBHOLD_S = 2.0
DEFAULT_OCCLUSION_BRIDGE_S = 6.0
DEFAULT_MERGE_BUILDS = True
DEFAULT_USE_ATTENTION = True

_ALLOWED_OPTIONS = frozenset({
    "timeline_fps",
    "timeline_width",
    "min_stretch_s",
    "min_subhold_s",
    "occlusion_bridge_s",
    "merge_builds",
    "use_attention",
})


def _num_opt(options: dict, key: str, default: float) -> float:
    raw = options.get(key, default)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{key} must be a number, got {raw!r}")
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"{key} must be finite, got {raw!r}")
    return val


def create(options: dict) -> VideoEngine:
    """Build ginger from `[options.video.ginger]`."""
    unknown = sorted(set(options) - _ALLOWED_OPTIONS)
    if unknown:
        raise ValueError(f"unknown sections option(s): {', '.join(unknown)}")

    timeline_fps = _num_opt(options, "timeline_fps", DEFAULT_TIMELINE_FPS)
    if not (0.5 <= timeline_fps <= 10.0):
        raise ValueError(f"timeline_fps must be between 0.5 and 10.0, got {options.get('timeline_fps')!r}")

    raw_width = options.get("timeline_width", DEFAULT_TIMELINE_WIDTH)
    if isinstance(raw_width, bool) or not isinstance(raw_width, int):
        raise ValueError(f"timeline_width must be an integer between 320 and 1280, got {raw_width!r}")
    if not (320 <= raw_width <= 1280):
        raise ValueError(f"timeline_width must be between 320 and 1280, got {raw_width!r}")

    min_stretch_s = _num_opt(options, "min_stretch_s", DEFAULT_MIN_STRETCH_S)
    if min_stretch_s <= 0.0:
        raise ValueError(f"min_stretch_s must be greater than 0, got {options.get('min_stretch_s')!r}")

    min_subhold_s = _num_opt(options, "min_subhold_s", DEFAULT_MIN_SUBHOLD_S)
    if min_subhold_s <= 0.0:
        raise ValueError(f"min_subhold_s must be greater than 0, got {options.get('min_subhold_s')!r}")

    occlusion_bridge_s = _num_opt(options, "occlusion_bridge_s", DEFAULT_OCCLUSION_BRIDGE_S)
    if occlusion_bridge_s < 0.0:
        raise ValueError(f"occlusion_bridge_s must be at least 0, got {options.get('occlusion_bridge_s')!r}")

    merge_builds = options.get("merge_builds", DEFAULT_MERGE_BUILDS)
    if not isinstance(merge_builds, bool):
        raise ValueError(f"merge_builds must be true or false, got {merge_builds!r}")

    use_attention = options.get("use_attention", DEFAULT_USE_ATTENTION)
    if not isinstance(use_attention, bool):
        raise ValueError(f"use_attention must be true or false, got {use_attention!r}")

    return SectionsEngine(
        timeline_fps=timeline_fps,
        timeline_width=raw_width,
        min_stretch_s=min_stretch_s,
        min_subhold_s=min_subhold_s,
        occlusion_bridge_s=occlusion_bridge_s,
        merge_builds=merge_builds,
        use_attention=use_attention,
    )
