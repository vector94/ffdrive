"""Types shared by the processing steps and the catalogue."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal, get_args

PlaceKind = Literal["shared_site", "personal_drive", "recording_platform", "folder"]
PLACE_KINDS: tuple[PlaceKind, ...] = get_args(PlaceKind)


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


@dataclass(frozen=True)
class FileRow:
    """A file found in a scanned place; `content_id` is None when it is empty or its bytes could not be read."""

    id: int
    place_name: str
    place_kind: PlaceKind
    path: Path
    size_bytes: int
    owner: str | None
    created_at: datetime | None
    modified_at: datetime | None
    state: str  # active, binned, removed, empty or unreadable
    note: str | None  # why it is unreadable, such as "password-protected"
    content_id: int | None
    sha256: str | None
    author: str | None
    title: str | None
    revision: str | None


@dataclass(frozen=True)
class ScanReport:
    """What one scan of a place found.

    `files`, `total_bytes` and `by_kind` (kind -> (number of files, bytes)) count every file present: active, empty
    and unreadable. `new`, `changed` and `removed` compare the files with the last scan. `unopened_folders` holds each
    subfolder that could not be opened, with the reason; folders are not files, so no count includes them.
    """

    place_id: int
    place_name: str
    files: int
    new: int
    changed: int
    removed: int
    empty: int
    unreadable: int
    total_bytes: int
    by_kind: dict[str, tuple[int, int]]
    unopened_folders: list[tuple[Path, str]]


@dataclass(frozen=True)
class DuplicateGroup:
    """Two or more active files with exactly the same content.

    `copies` are in keep order, so `copies[0]` is `keep`. `extra_bytes` is what the other copies take:
    `size_bytes` times one less than the number of copies.
    """

    content_id: int
    sha256: str
    size_bytes: int
    copies: list[FileRow]
    keep: FileRow
    extra_bytes: int
