"""Types shared by the processing steps and the catalogue."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, get_args

PlaceKind = Literal["shared_site", "personal_drive", "recording_platform", "folder"]
PLACE_KINDS: tuple[PlaceKind, ...] = get_args(PlaceKind)

# The states of the files present in a place, the ones every total counts: they take space whether or not they can
# be read. Removed files are not present.
PRESENT_STATES: tuple[str, ...] = ("active", "empty", "unreadable")

DEFAULT_LARGE_BYTES: dict[str, int] = {
    "recording": 200_000_000,
    "pdf": 20_000_000,
    "document": 20_000_000,
    "image": 5_000_000,
    "other": 100_000_000,
}


@dataclass(frozen=True)
class Rules:
    """The rules on the Settings page: what counts as large, the importance cut-off, what scans skip, and what
    counts as important."""

    large_bytes: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_LARGE_BYTES))
    leave_alone_from: float = 0.5
    skip_rules: tuple[str, ...] = ()
    important_rules: tuple[str, ...] = ()
    changed_by: str | None = None
    changed_at: datetime | None = None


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
    text: str  # the plain reading, which matching compares
    use_count: int
    read_text: str | None = None  # the closer reading of a slide first seen in a recording; None for PDF pages
    unread_share: float | None = None  # how much of what is drawn on it read_text leaves out
    notes: str = ""  # a deck slide's speaker notes


@dataclass(frozen=True)
class PieceRecord:
    """A piece: one slide and what was said with it, or one page or slide of a document."""

    id: int
    content_id: int
    ordinal: int
    slide_id: int | None
    page_number: int | None  # the page or slide; for a recording, the shown slide's page in its document
    start_s: float | None  # recordings
    end_s: float | None
    speaker: str | None
    slide_text: str
    spoken_text: str
    resolved_text: str  # the context header, then the slide and spoken text
    exact_codes: list[str]
    source_date: datetime | None
    date_source: str
    superseded_in: int | None  # the newer version that changed or dropped this slide
    successor_id: int | None  # the changed slide's piece in that version


@dataclass(frozen=True)
class PackageMeta:
    """A content's smaller version: where it is, its size, what kind it is, and whether it warns of motion."""

    package_dir: Path
    package_bytes: int
    level: str | None  # A or B for a recording, pdf for a PDF's smaller copy; None for one made before levels were kept
    motion_warning: bool  # the recording shows continuous motion that still slides may miss


@dataclass(frozen=True)
class SourceRecord:
    id: int
    kind: str  # pdf, pptx, document, image or recording
    path: Path
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class FigureRecord:
    """A picture embedded in a page of a document. The same picture is stored once, at `image_path`."""

    id: int
    content_id: int
    page_number: int
    image_path: Path
    width: int  # the picture's own size in pixels
    height: int
    bbox: tuple[float, float, float, float]  # where it sits on the page, in points


@dataclass(frozen=True)
class ContentFingerprint:
    """A file's content fingerprint, made by storage/content.py. `sha256` is None when the content cannot be read:
    `note` says why, and the file is only compared by its bytes."""

    method: str
    sha256: str | None
    left_out: dict[str, str | None] = field(default_factory=dict)  # the fields left out and their values
    note: str | None = None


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
    state: str  # active, removed, empty or unreadable
    note: str | None  # why it is unreadable, such as "password-protected"
    content_id: int | None
    sha256: str | None
    author: str | None
    title: str | None
    revision: str | None
    doc_number: str | None = None  # a document number written in full in its name or properties
    doc_date: datetime | None = None  # the document's own date, from where date_source says
    date_source: str = "unknown"  # metadata (inside the file), filename, file_mtime (its modified time) or unknown
    content_method: str | None = None  # the content fingerprint's method and version; None: not made yet
    content_sha256: str | None = None  # the content fingerprint; None: not made yet, or the content cannot be read
    left_out: tuple[tuple[str, str | None], ...] = ()  # the fields the fingerprint leaves out, and values, by name
    media_info: dict[str, Any] | None = None  # sizes, length, embedded pictures read when scanning; None: not read yet
    importance: float | None = None  # how important the file is, from 0 to 1; None: not known
    accessed_at: datetime | None = None  # when the file was last opened on disk, as the last scan saw it
    important: bool = False
    important_rule: str | None = None

    @property
    def is_important(self) -> bool:
        return self.important or self.important_rule is not None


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
    skipped: int = 0


@dataclass(frozen=True)
class LogEntry:
    """One decision a processing step made on a file, from the processing log: a plain line, and the numbers behind
    it in `data`. Entries of one run share its `run_id`."""

    run_id: str
    at: datetime
    step: str  # check, speech, slides, link or package
    event: str  # what happened, such as "blank" or "matched"
    message: str
    data: dict


@dataclass(frozen=True)
class DuplicateGroup:
    """Two or more active files with exactly the same content: the same bytes, or the same content fingerprint.

    `copies` are in keep order, so `copies[0]` is `keep`. `content_id`, `sha256` and `size_bytes` are the kept copy's.
    `extra_bytes` is the space the other copies take together. `match` is "same bytes" (every copy's bytes are the
    same) or "same content"; `differs_in` names the fields the content fingerprint leaves out whose values differ
    between the copies, in name order.
    """

    content_id: int
    sha256: str
    size_bytes: int
    copies: list[FileRow]
    keep: FileRow
    extra_bytes: int
    match: str
    differs_in: list[str]


@dataclass(frozen=True)
class FileSaving:
    """What one file in a scanned place takes before and after."""

    path: Path
    place_name: str
    before_bytes: int
    after_bytes: int
    cause: str  # "duplicate" (a copy not kept: 0 after), "smaller version" (its package after) or "kept"


@dataclass(frozen=True)
class SavingsReport:
    """How much space the scanned places take before and after (9.1, 9.2, 9.4).

    `before_bytes` counts every file present: active, empty and unreadable. `after_bytes` includes ffdrive's own
    data, `own_data_bytes`. `saved_share` is (before - after) / before, or 0 when before is 0 (N5.2); it is negative
    when ffdrive's own data is more than it saves. `by_cause` gives the space saved by "duplicates", then by
    "smaller versions". `files` holds one FileSaving per file counted in "before".
    """

    before_bytes: int
    after_bytes: int
    saved_bytes: int
    saved_share: float
    by_cause: dict[str, int]
    own_data_bytes: int
    files: list[FileSaving]
