"""Today's speech engine: faster-whisper on the CPU, in a process of its own.

Nothing here may import OpenCV: the speech process imports this package again (see whisper.py).
"""

from __future__ import annotations

from ffdrive.engines.speech.faster_whisper.whisper import DEFAULT_MODEL, FasterWhisper
from ffdrive.engines.speech.interface import SpeechEngine


def create(options: dict) -> SpeechEngine:
    """Option `model`: the Whisper model, such as "large-v3-turbo" (the default) or "tiny.en"."""
    return FasterWhisper(options.get("model", DEFAULT_MODEL))
