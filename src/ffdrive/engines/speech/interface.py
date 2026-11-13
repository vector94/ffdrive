"""Turning speech into sentences with times: what every speech engine does.

Shared, whichever engine runs: subtitles inside the file, and a .vtt or .srt file beside it, are used first, and the
sound is taken out of the recording as a 16 kHz mono 16-bit WAV before an engine is asked.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from ffdrive.core.models import Sentence


class SpeechEngine(Protocol):
    model: str  # what does the transcribing, as the processing log names it

    def transcribe(self, audio: Path, *, progress: Callable[[float], None]) -> list[Sentence]:
        """The sentences spoken in `audio`, a 16 kHz mono 16-bit WAV. `progress` is given the seconds of sound done
        so far, never more than the sound lasts."""
        ...
