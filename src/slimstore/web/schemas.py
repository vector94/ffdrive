"""The shapes of the API's replies. Declared so FastAPI checks every reply against them and publishes them in its
OpenAPI schema, from which the React app's TypeScript types are generated (ui/openapi.json)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from slimstore.models import PlaceKind

PagedKind = Literal["pdf", "document", "image"]  # 按页读取的文件


class KindTotals(BaseModel):
    files: int
    bytes: int


class UnopenedFolder(BaseModel):
    path: str
    reason: str


class ScanReply(BaseModel):
    place_id: int
    place_name: str
    root: str  # the place's folder, as stored: the paths of its files start with it
    files: int
    new: int
    changed: int
    removed: int
    empty: int
    unreadable: int
    total_bytes: int
    by_kind: dict[str, KindTotals]
    unopened_folders: list[UnopenedFolder]


class FlaggedFile(BaseModel):
    """An empty file, or one that cannot be read, with why."""
    path: str
    state: Literal["empty", "unreadable"]
    note: str | None


class PlaceTotals(BaseModel):
    name: str
    root: str  # its folder
    kind: PlaceKind
    files: int
    bytes: int
    by_kind: dict[str, KindTotals]
    empty: int
    unreadable: int
    flagged: list[FlaggedFile]


ContentKind = Literal["recording", "pdf", "document", "image", "other"]


class FileLeafReply(BaseModel):
    name: str
    path: str
    bytes: int
    kind: ContentKind


class FolderNodeReply(BaseModel):
    name: str
    path: str
    bytes: int
    files: int
    by_kind: dict[str, int]
    folders: list[FolderNodeReply]
    items: list[FileLeafReply]
    smaller_files: int
    smaller_bytes: int


class PlaceTreeReply(BaseModel):
    name: str
    root: str
    kind: PlaceKind
    tree: FolderNodeReply


class CopyReply(BaseModel):
    """Where one copy of a file is."""
    place_name: str
    place_kind: PlaceKind
    path: str


class GroupCopy(CopyReply):
    keep: bool


class DuplicateGroupReply(BaseModel):
    content_id: int
    sha256: str
    size_bytes: int
    extra_bytes: int
    keep: CopyReply
    copies: list[GroupCopy]  # in keep order, the kept copy first
    match: Literal["same bytes", "same content"]  # 每一份的字节都相同，或者只有保存时的字段不同
    differs_in: list[str]  # 几份之间值不同的、内容指纹去掉的字段


class FileSavingReply(BaseModel):
    path: str
    place_name: str
    before_bytes: int
    after_bytes: int
    cause: Literal["duplicate", "smaller version", "kept"]


class SavingsReply(BaseModel):
    before_bytes: int
    after_bytes: int
    saved_bytes: int
    saved_share: float
    by_cause: dict[str, int]
    own_data_bytes: int
    files: list[FileSavingReply] | None = None  # only when asked for, with ?files=1


class JobReply(BaseModel):
    id: int
    name: str
    path: str
    kind: Literal["pdf", "document", "image", "recording"]
    status: Literal["waiting", "working", "done", "failed"]
    step: str | None
    message: str
    size_before: int | None
    size_after: int | None
    fraction: float | None
    detail: str
    started: float | None
    finished: float | None


class PagedItem(BaseModel):
    kind: PagedKind
    id: int
    name: str
    path: str
    size_before: int
    places: list[str]  # the places holding its files; "Added in the app" for files added in the app
    pages: int


class RecordingItem(BaseModel):
    kind: Literal["recording"]
    id: int
    name: str
    path: str
    size_before: int
    places: list[str]
    duration_s: float | None  # None until its package exists
    size_after: int | None


LibraryItem = Annotated[PagedItem | RecordingItem, Field(discriminator="kind")]


class PageSource(BaseModel):
    """幻灯片是某个按页读取的文件的一页：文件名、它的类别和页码。"""
    file: str
    kind: PagedKind
    page: int


class PictureSource(BaseModel):
    picture: Literal[True]


class SlideInfo(BaseModel):
    id: int
    text: str
    image: str
    source: PageSource | PictureSource


class SentenceReply(BaseModel):
    start: float
    end: float
    text: str
    unsure: bool
    speaker: str | None


class Section(BaseModel):
    start: float
    end: float
    kind: Literal["slide", "speaker_only", "none"]
    slide: SlideInfo | None
    thumbnail: str | None
    sentences: list[SentenceReply]


class RecordingDocument(BaseModel):
    kind: Literal["recording"]
    id: int
    name: str
    sections: list[Section]
    item: RecordingItem  # its row in the library: where it is, its places, length and sizes


class Page(BaseModel):
    page: int
    slide_id: int
    text: str
    image: str


class PagedDocument(BaseModel):
    kind: PagedKind
    id: int
    name: str
    pages: list[Page]
    item: PagedItem


Document = Annotated[RecordingDocument | PagedDocument, Field(discriminator="kind")]


class AddReply(BaseModel):
    queued: list[str]
    skipped: list[str]


class UploadReply(BaseModel):
    queued: list[str]


class DeleteReply(BaseModel):
    deleted: int


class ForgetReply(BaseModel):
    forgotten: str
    files: int


class LogEntry(BaseModel):
    """One decision a processing step made: a plain line, and the numbers behind it."""
    run_id: str
    at: datetime
    step: str
    event: str
    message: str
    data: dict[str, Any]


class Health(BaseModel):
    postgres: Literal["ok", "down"]
    message: str
