"""The shapes of the API's replies. Declared so FastAPI checks every reply against them and publishes them in its
OpenAPI schema, from which the React app's TypeScript types are generated (ui/openapi.json)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from ffdrive.core.models import PlaceKind

PagedKind = Literal["pdf", "pptx", "document", "image"]  # the kinds of file read page by page
ContentKind = Literal["recording", "pdf", "pptx", "document", "image", "other"]  # what a file in storage holds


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


class FileLeafReply(BaseModel):
    """A file in the folder map."""
    name: str
    path: str
    bytes: int
    kind: ContentKind
    important: bool = False


class FolderNodeReply(BaseModel):
    """A folder in the folder map: what it holds in all, its subfolders, and its largest files."""
    name: str
    path: str
    bytes: int
    files: int
    by_kind: dict[str, int]  # the space each kind of file takes in it, subfolders included
    folders: list[FolderNodeReply]
    items: list[FileLeafReply]  # the largest files directly in it
    smaller_files: int  # the files directly in it that are left out of items, as one
    smaller_bytes: int
    important_files: int  # of its files, those marked important, subfolders included


class MarkImportantRequest(BaseModel):
    """Mark, or unmark, as important a file of a place, or every file in a folder of it and below."""
    place: str
    path: str  # relative to the place's folder; "" the whole place
    important: bool


class MarkImportantReply(BaseModel):
    files: int  # the files at that path
    changed: int  # those whose mark changed


class PlaceTreeReply(BaseModel):
    """A scanned place as a tree of folders, for the folder map."""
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
    match: Literal["same bytes", "same content"]  # every copy has the same bytes, or only fields set on saving differ
    differs_in: list[str]  # the fields the content fingerprint leaves out whose values differ between the copies


class SubclipReply(BaseModel):
    child_content_id: int
    parent_content_id: int
    child: CopyReply
    parent: CopyReply
    child_size_bytes: int
    parent_size_bytes: int
    child_duration_s: float
    parent_duration_s: float
    offset_s: float
    end_s: float
    matched_share: float
    audio_coverage: float
    visual_coverage: float
    max_unmatched_s: float
    quality_ok: bool
    extraction_verified: bool
    ready_to_clean: bool
    block_reason: str | None


class NearDuplicateReply(BaseModel):
    older_content_id: int
    newer_content_id: int
    older: CopyReply
    newer: CopyReply
    older_size_bytes: int
    newer_size_bytes: int
    older_revision: str | None
    newer_revision: str | None
    doc_number: str | None
    older_slides: int
    newer_slides: int
    shared_slides: int
    added_slides: int
    changed_slides: int
    removed_slides: int
    similarity: float
    in_library: bool
    summary: str


class FileSavingReply(BaseModel):
    path: str
    place_name: str
    before_bytes: int
    after_bytes: int
    cause: Literal["duplicate", "smaller version", "compressed", "kept"]


class ScenarioSavingReply(BaseModel):
    key: Literal["duplicates_only", "balanced", "maximum"]
    name: str
    what: str
    before_bytes: int
    after_bytes: int
    saved_bytes: int
    saved_share: float
    estimated: bool


class ComputeCostReply(BaseModel):
    processed_files: int
    processing_seconds: float
    estimated_total_seconds: float
    compute_cost_eur: float
    annual_storage_saved_eur: float


class SavingsReply(BaseModel):
    before_bytes: int
    after_bytes: int
    saved_bytes: int
    saved_share: float
    by_cause: dict[str, int]
    own_data_bytes: int
    bin_bytes: int = 0
    cleaned_in_bin_freed_bytes: int = 0
    purged_bytes: int = 0
    scenarios: list[ScenarioSavingReply] = []
    compute: ComputeCostReply
    files: list[FileSavingReply] | None = None  # only when asked for, with ?files=1
    freed_bytes: int = 0  # what clean-up has freed from the places, in the bin or for good
    would_free_bytes: int = 0  # what the open proposals would free
    would_free_estimated: bool = False
    open_proposals: int = 0


class JobReply(BaseModel):
    id: int
    name: str
    path: str
    kind: Literal["pdf", "pptx", "document", "image", "recording"]
    status: Literal["waiting", "working", "done", "failed"]
    step: str | None
    message: str
    size_before: int | None
    size_after: int | None
    fraction: float | None
    detail: str
    started: float | None
    finished: float | None


DateSource = Literal["metadata", "filename", "file_mtime", "unknown"]


class DocumentItem(BaseModel):
    """A file read page by page in the library: a PDF, a PowerPoint deck, a document or a picture."""

    kind: PagedKind
    id: int
    name: str
    path: str
    size_before: int
    places: list[str]  # the places holding its files; "Added in the app" for files added in the app
    pages: int  # its pages, or a deck's slides
    size_after: int | None  # a PDF's smaller copy, which loses nothing; None when it is kept as it is
    revision: str | None  # its revision, from its name, such as B for "Roadmap rev B.pdf"
    doc_date: datetime | None  # its own date
    date_source: DateSource  # where that date came from: inside the file, its name, or when it was last changed
    drawn_from_text: bool  # a deck whose slide pictures were drawn from its text, without LibreOffice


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
    package_level: Literal["A", "B", "C"] | None  # its smaller version's level; None until it exists
    has_audio: bool  # its smaller version keeps the speech as sound, for Watch mode
    motion_warning: bool  # much of it shows continuous motion, which the slides kept may miss


LibraryItem = Annotated[DocumentItem | RecordingItem, Field(discriminator="kind")]


class PdfSource(BaseModel):
    """Where a slide shown in a recording came from: a page of a file read page by page, such as a deck's slide."""

    pdf: str  # the file's name
    page: int
    kind: PagedKind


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
    """The pages of a file read page by page, or a deck's slides."""

    kind: PagedKind
    id: int
    name: str
    pages: list[PdfPage]
    item: DocumentItem


Document = Annotated[RecordingDocument | PdfDocument, Field(discriminator="kind")]


class VersionReply(BaseModel):
    """Another version of a document."""

    content_id: int
    name: str
    kind: str
    revision: str | None
    slides: int
    in_library: bool  # added to ffdrive, so it can be opened and compared


class ShownReply(BaseModel):
    """A recording that shows a document's slides, or a document whose slides a recording shows."""

    content_id: int
    name: str
    kind: str
    first_start_s: float  # when the recording first shows one of them
    slides: int


class SharedReply(BaseModel):
    """Another file holding some of the same slides."""

    content_id: int
    name: str
    kind: str
    slides: int


class RelatedReply(BaseModel):
    copies: list[CopyReply]  # where the file is stored in the scanned places
    older_versions: list[VersionReply]  # nearest first
    newer_versions: list[VersionReply]  # nearest first
    recordings_showing: list[ShownReply]
    decks_shown: list[ShownReply]
    shared_slides: list[SharedReply]


class SlideSide(BaseModel):
    slide_id: int
    page: int | None
    image: str
    text: str


class WordToken(BaseModel):
    op: Literal["same", "removed", "added"]
    word: str
    number: bool  # a number, such as X9 or 120W: a changed one stands out


class SlideDiffReply(BaseModel):
    change: Literal["unchanged", "changed", "added", "removed"]
    older: SlideSide | None
    newer: SlideSide | None
    words: list[WordToken]  # the newer slide's words, with the older's left out


class VersionInfo(BaseModel):
    id: int
    name: str
    kind: Literal["pdf", "pptx"]
    revision: str | None
    pages: int


class DiffCounts(BaseModel):
    unchanged: int
    changed: int
    added: int
    removed: int


class VersionDiffReply(BaseModel):
    older: VersionInfo
    newer: VersionInfo
    counts: DiffCounts
    slides: list[SlideDiffReply]  # in the newer version's order; a removed slide after the one it followed


class AddReply(BaseModel):
    queued: list[str]
    skipped: list[str]


class UploadReply(BaseModel):
    queued: list[str]


class BrowseEntryReply(BaseModel):
    name: str
    path: str
    kind: Literal["folder", "file"]
    size_bytes: int | None = None


class BrowseReply(BaseModel):
    path: str
    parent: str | None
    selected_file: str | None = None
    entries: list[BrowseEntryReply]


class PathInspectReply(BaseModel):
    exists: bool
    kind: Literal["folder", "file"] | None
    resolved: str | None
    processable: bool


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


class PersonaOptionReply(BaseModel):
    name: str
    principals: list[str]


class DemoPersonaRequest(BaseModel):
    name: str


class DemoPersonaReply(BaseModel):
    viewing_as: str
    principals: list[str]


class ExportSummaryReply(BaseModel):
    items: int
    passages: int
    unique_slides: int
    deduplicated_slide_uses: int
    deduplicated_file_copies: int
    superseded_passages_skipped: int


class Health(BaseModel):
    postgres: Literal["ok", "down"]
    message: str
    search: Literal["ok", "down"]  # the search engine
    search_message: str  # how to start it when it is down
    answers: Literal["ok", "down"]  # the models that decide and write answers
    answers_message: str
    index_waiting: int  # changes not yet in the search index
    meaning: Literal["ok", "off"]  # search by meaning: off when the search model is not on this laptop
    meaning_message: str
    viewing_as: str = "Everyone"
    principals: list[str] = ["*"]
    demo_personas: list[PersonaOptionReply] | None = None


class SearchRequest(BaseModel):
    query: str
    places: list[str] | None = None
    kinds: list[Literal["recording", "pdf", "pptx", "document", "image"]] | None = None
    after: date | None = None
    before: date | None = None
    include_older_versions: bool = False
    limit: int = Field(default=10, ge=1, le=50)


class SearchHitReply(BaseModel):
    piece_id: int
    content_id: int
    content_kind: str
    name: str
    places: list[str]
    page_number: int | None
    start_s: float | None
    end_s: float | None
    slide_id: int | None
    slide_text: str
    spoken_text: str
    revision: str | None
    source_date: datetime | None
    date_source: str
    older_version: str | None  # "Older version: Rev B" when shown next to its newer version
    score: float
    link: str  # where the viewer opens it: the moment of a recording, or the page of a document
    where: str  # the same in words: "00:00:14, slide 2", "page 3"
    file_id: int | None = None


class SearchReply(BaseModel):
    hits: list[SearchHitReply]
    steps: list[dict[str, Any]]  # how it was found, for the fold-out
    trace_id: str | None = None


class AskTurn(BaseModel):
    """An earlier question in the conversation, and the answer it got."""
    question: str = Field(max_length=2_000)
    answer: str = Field(max_length=8_000)


class AskRequest(BaseModel):
    question: str
    history: list[AskTurn] = Field(default_factory=list, max_length=20)  # the turns before, oldest first
    places: list[str] | None = None
    kinds: list[Literal["recording", "pdf", "pptx", "document", "image"]] | None = None
    after: date | None = None
    before: date | None = None
    include_older_versions: bool = False


class CitationReply(BaseModel):
    n: int  # the [n] in the answer's text
    piece_id: int
    name: str
    link: str
    where: str
    date_label: str  # "10 Mar 2026", with ", dated by file time" when the date is only the file's time


class AskReply(BaseModel):
    status: Literal["answered", "nothing_found", "passages", "chat"]  # passages: no answer models; chat: small talk
    text: str | None
    citations: list[CitationReply]
    hits: list[SearchHitReply]  # the passages it came from; for nothing found, the closest ones
    trace_id: str
    message: str | None  # what to start when answers are not available


class QuestionTrace(BaseModel):
    trace_id: str
    asked_at: datetime
    actor: str
    query: str
    mode: Literal["search", "ask"]
    steps: list[dict[str, Any]]
    status: str
    answer: str | None
    shown_piece_ids: list[int]
    cited_piece_ids: list[int]
    duration_ms: int


class GraphNodeReply(BaseModel):
    file_id: int
    name: str
    place: str
    path: str
    kind: ContentKind
    size_bytes: int
    modified_at: datetime | None
    depth: int | None
    via: int | None
    more: int


class GraphEdgeReply(BaseModel):
    from_file: int
    to_file: int
    kind: str
    strength: float
    evidence: str
    directed: bool


class ExtractableReply(BaseModel):
    extractable: bool  # always true: a file that cannot be downloaded answers 409 with why


class FilePreviewReply(BaseModel):
    """What the Search page shows of a file before it is downloaded."""
    file_id: int
    name: str
    place: str
    path: str  # within its place
    kind: ContentKind
    size_bytes: int
    modified_at: datetime | None
    pages: int | None  # its pages or slides; None for a kind that has none
    pictures: int  # how many of its first pages have a picture, at /api/files/{file_id}/pages/{n}
    text: str  # its opening text
    note: str | None  # what the preview cannot show, and why
    library_link: str | None  # where it opens in the Library, once processed


class RelationGraphReply(BaseModel):
    focus: int
    nodes: list[GraphNodeReply]
    edges: list[GraphEdgeReply]


class FileHitReply(BaseModel):
    file_id: int
    name: str
    place: str
    path: str
    kind: ContentKind
    size_bytes: int
    modified_at: datetime | None
    matched_in: Literal["name", "title", "text"]
    snippet: str | None


class FileHitsReply(BaseModel):
    query: str
    hits: list[FileHitReply]


class RelationsRunReply(BaseModel):
    added: int
    updated: int
    removed: int
