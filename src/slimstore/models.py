"""Types shared by the processing steps and the catalogue."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, get_args

PlaceKind = Literal["shared_site", "personal_drive", "recording_platform", "folder"]
PLACE_KINDS: tuple[PlaceKind, ...] = get_args(PlaceKind)

# The states of the files present in a place, the ones every total counts: they take space whether or not they can
# be read. Binned and removed files are not present.
PRESENT_STATES: tuple[str, ...] = ("active", "empty", "unreadable")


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
    kind: str  # pdf、document、image 或 recording
    path: Path
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class FigureRecord:
    """文档某一页上嵌入的一张图片。同样的图片在 `image_path` 只存一份。"""

    id: int
    content_id: int
    page_number: int
    image_path: Path
    width: int  # 图片本身的像素尺寸
    height: int
    bbox: tuple[float, float, float, float]  # 页面上的位置，单位是 point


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
    content_method: str | None  # 内容指纹的方法和版本；None：还没有算
    content_sha256: str | None  # 内容指纹；None：还没有算，或者内容读不出来
    left_out: tuple[tuple[str, str | None], ...]  # 内容指纹去掉的字段和它们的值，按名字排序
    media_info: dict[str, Any] | None = None  # 扫描时读出的尺寸、时长、内嵌图片等结构信息；None：还没有读
    importance: float | None = None  # 重要程度，0 到 1；None：还没有算出来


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
    """两个或更多内容完全相同的活动文件：字节相同，或者内容指纹相同。

    `copies` are in keep order, so `copies[0]` is `keep`. `content_id`、`sha256` 和 `size_bytes` 是保留的那一份的。
    `extra_bytes` 是其余几份一共占的空间。`match` 是 "same bytes"（每一份的字节都相同）或者 "same content"；
    `differs_in` 是几份之间值不同的、内容指纹去掉的字段，按名字排序。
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

    `before_bytes` counts every file present: active, empty and unreadable. `after_bytes` includes Slimstore's own
    data, `own_data_bytes`. `saved_share` is (before - after) / before, or 0 when before is 0 (N5.2); it is negative
    when Slimstore's own data is more than it saves. `by_cause` gives the space saved by "duplicates", then by
    "smaller versions". `files` holds one FileSaving per file counted in "before".
    """

    before_bytes: int
    after_bytes: int
    saved_bytes: int
    saved_share: float
    by_cause: dict[str, int]
    own_data_bytes: int
    files: list[FileSaving]
