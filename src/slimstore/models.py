"""Types shared by the processing steps and the catalogue."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class ScreenKind(StrEnum):
    BLANK = "blank"
    SPEAKER_ONLY = "speaker_only"
    SLIDE = "slide"


@dataclass(frozen=True)
class Sentence:
    start_s: float
    end_s: float
    text: str
    unsure: bool = False
    speaker: str | None = None


@dataclass(frozen=True)
class SlideSpan:
    """A stretch of a recording: the slide on screen, or a speaker with no slide."""

    slide_id: int | None
    kind: ScreenKind
    start_s: float
    end_s: float
    thumbnail: Path | None = None


@dataclass(frozen=True)
class LinkedSentence:
    sentence: Sentence
    slide_id: int | None


@dataclass(frozen=True)
class SlideRecord:
    id: int
    origin_source_id: int
    page_number: int | None
    image_path: Path | None
    phash: int
    text: str
    use_count: int


@dataclass(frozen=True)
class SourceRecord:
    id: int
    kind: str  # "pdf" or "recording"
    path: Path
    size_bytes: int
    sha256: str
