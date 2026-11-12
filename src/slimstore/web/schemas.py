"""The shapes of the API's replies. Declared so FastAPI checks every reply against them and publishes them in its
OpenAPI schema, from which the React app's TypeScript types are generated (ui/openapi.json)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from slimstore.models import PlaceKind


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
    kind: Literal["pdf", "pptx", "recording"]
    status: Literal["waiting", "working", "done", "failed"]
    step: str | None
    message: str
    size_before: int | None
    size_after: int | None
    fraction: float | None
    detail: str
    started: float | None
    finished: float | None


class DocumentItem(BaseModel):
    """A PDF or a PowerPoint deck in the library."""

    kind: Literal["pdf", "pptx"]
    id: int
    name: str
    path: str
    size_before: int
    places: list[str]  # the places holding its files; "Added in the app" for files added in the app
    pages: int  # a PDF's pages, or a deck's slides
    size_after: int | None  # its smaller copy, which loses nothing; None when it is kept as it is


class RecordingItem(BaseModel):
    kind: Literal["recording"]
    id: int
    name: str
    path: str
    size_before: int
    places: list[str]
    duration_s: float | None  # None until its package exists
    size_after: int | None
    partly_read_slides: int  # slides it shows that are only partly read


LibraryItem = Annotated[DocumentItem | RecordingItem, Field(discriminator="kind")]


class PdfSource(BaseModel):
    """Where a slide shown in a recording came from: a PDF's page, or a deck's slide."""

    pdf: str  # the file's name
    page: int
    kind: Literal["pdf", "pptx"]


class PictureSource(BaseModel):
    picture: Literal[True]


class SlideInfo(BaseModel):
    id: int
    text: str
    image: str
    source: PdfSource | PictureSource
    partly_read: bool  # much of what is drawn on it is not in its text: a diagram, a picture, or tiny text
    notes: str  # a deck slide's speaker notes; "" for none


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


class PdfPage(BaseModel):
    page: int  # a PDF's page, or a deck's slide
    slide_id: int
    text: str
    notes: str  # a deck slide's speaker notes; "" for none
    image: str


class PdfDocument(BaseModel):
    """A PDF's pages, or a deck's slides."""

    kind: Literal["pdf", "pptx"]
    id: int
    name: str
    pages: list[PdfPage]
    item: DocumentItem


Document = Annotated[RecordingDocument | PdfDocument, Field(discriminator="kind")]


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
