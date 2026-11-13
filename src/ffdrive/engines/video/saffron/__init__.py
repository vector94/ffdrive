"""saffron: the autonomous agentic video curator (formerly "agentic"). It pairs fast deterministic screen scanning with
a bounded multimodal vision-language budget.

Obvious static text slides, blank screens, speaker webcams and clear progressive builds are resolved deterministically in
streaming memory. Ambiguous moments—unbacked spoken visual cues ("as shown in this chart"), low-OCR diagrams or B-roll,
and borderline visual state transitions—are ranked by priority and adjudicated by a local vision-language model in Ollama
(`gemma4:e4b-it-qat` by default) within a strict call budget (`max_vlm_calls`). When Ollama is off or `max_vlm_calls = 0`,
the engine runs deterministically without failing.
"""

from __future__ import annotations

from dataclasses import dataclass
import os

from ffdrive.engines.video.interface import VideoEngine

DEFAULT_VLM_MODEL = "gemma4:e4b-it-qat"
LOCAL_OLLAMA = "http://127.0.0.1:11434"
DEFAULT_MAX_VLM_CALLS = 12
DEFAULT_MIN_STRETCH_S = 3.0


@dataclass(frozen=True)
class AgenticConfig:
    """Configuration and compute budget for `AgenticVideoEngine`."""

    vlm_model: str = DEFAULT_VLM_MODEL
    ollama_url: str = LOCAL_OLLAMA
    use_vlm: bool = True
    max_vlm_calls: int = DEFAULT_MAX_VLM_CALLS
    read_diagrams: bool = True
    rescue_spoken_gaps: bool = True
    min_stretch_s: float = DEFAULT_MIN_STRETCH_S


def _as_bool(value: object, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise ValueError(f"expected true or false, got {value!r}")


def create(options: dict) -> VideoEngine:
    """Build saffron (`AgenticVideoEngine`) from `[options.video.saffron]`."""
    from ffdrive.engines.video.saffron.engine import AgenticVideoEngine

    raw_url = options.get("url") or os.environ.get("FFDRIVE_OLLAMA_URL") or LOCAL_OLLAMA
    url = str(raw_url).strip().rstrip("/") or LOCAL_OLLAMA
    model = str(options.get("vlm_model", DEFAULT_VLM_MODEL)).strip()
    if not model:
        raise ValueError("vlm_model must not be empty")

    max_calls = int(options.get("max_vlm_calls", DEFAULT_MAX_VLM_CALLS))
    if max_calls < 0:
        raise ValueError(f"max_vlm_calls must be >= 0, got {max_calls}")

    min_stretch_s = float(options.get("min_stretch_s", DEFAULT_MIN_STRETCH_S))
    if min_stretch_s <= 0:
        raise ValueError(f"min_stretch_s must be > 0, got {min_stretch_s}")

    cfg = AgenticConfig(
        vlm_model=model,
        ollama_url=url,
        use_vlm=_as_bool(options.get("use_vlm"), True),
        max_vlm_calls=max_calls,
        read_diagrams=_as_bool(options.get("read_diagrams"), True),
        rescue_spoken_gaps=_as_bool(options.get("rescue_spoken_gaps"), True),
        min_stretch_s=min_stretch_s,
    )
    return AgenticVideoEngine(cfg)
