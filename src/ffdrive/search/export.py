"""Clean, permission-filtered, deduplicated data export for AI & analytics teams (UC12: 12.1–12.4).

Reads directly from PostgreSQL (the source of truth for permissions, revisions, and pieces):
  - 12.1: Structured clean text, template-stripped slide text, and speech transcripts in JSONL, JSON, or Markdown.
  - 12.2: Full provenance per item and passage (file name, permitted places & paths, owners, authors, doc_number,
          revision, source_date + date_source, and viewer link).
  - 12.3: Strictly filtered by `principals | {"*"}` against `content_access`, `piece_access`, and `places.acl_principals`.
          Restricted newer revisions never supersede or reveal themselves to callers who cannot open them.
  - 12.4: Deduplicated at both the file-copy level (multiple copies collapse into one item's `locations`) and the
          canonical slide level (each shared `slide_id` is emitted once; later decks/recordings reference `slide_ref`
          and emit only their new spoken words or notes).

Every format also gives one `item` record per file with everything ffdrive knows about it: its title, size, media
details and every property it carries, each copy's place and dates, who may open it, its older and newer versions,
its links to other files, and how it was processed. The `bundle` format is a zip that adds what text cannot hold: each
unique slide's picture once, the figures in documents, each level-B recording's speech as sound, and the transcripts,
all named by relative path from `corpus.jsonl` and `corpus.md`.
"""

from __future__ import annotations

import json
import zipfile
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Literal

from ffdrive.core.catalogue import APP_PLACE, Catalogue
from ffdrive.core.kinds import content_kind
from ffdrive.core.readable import clock, size
from ffdrive.engines.search_index.interface import SearchFilters
from ffdrive.processing.library import slide_picture, time_param
from ffdrive.processing.package import AUDIO
from ffdrive.processing.versions import without_template
from ffdrive.storage.large import MEDIA_INFO_VERSION, inspect_media
from ffdrive.storage.relations import DIRECTED

ExportFormat = Literal["jsonl", "json", "markdown", "bundle"]
TextFormat = Literal["jsonl", "json", "markdown"]
BUNDLE_NAME = "ffdrive-ai-data.zip"
_ALREADY_PACKED = {".webp", ".png", ".jpg", ".jpeg", ".gif", ".opus", ".ogg", ".mp3", ".m4a"}  # stored, not deflated
_MEDIA_LEFT_OUT = {"v", "pictures", "properties"}  # media details the item gives elsewhere, or that say nothing new


BUNDLE_README = """# Clean data for AI, from ffdrive

The content of the files you may open, with everything ffdrive knows about them, ready for AI and analytics tools.
No content is in it twice: a slide shown by many files is here once, and the copies of a file are one item.

## Files

- `corpus.jsonl`: one JSON record per line; the records are below. Pictures and sound are named by their path here.
- `corpus.md`: the same, to read: the slides as pictures, and a link to each moment of sound.
- `slides/<slide id>.<ext>`: each unique slide's picture, once, however many files show it.
- `figures/<item>-p<page>-<n>.<ext>`: the pictures inside documents.
- `audio/<item>.opus`: a recording's speech, where ffdrive kept it as sound (level B).
- `transcripts/<item>.vtt` and `transcripts/<item>.chapters.vtt`: a recording's transcript and chapters, as subtitles.

## Records in corpus.jsonl

- `meta`: when it was exported, whose access it covers (`principals_scope`), and the counts.
- `slide`: a unique slide: `slide_id`, its picture (`image`), its text without the deck's template (`clean_text`), its
  speaker `notes`, a fingerprint (`phash`), and the file and page it first came from.
- `item`: a file: its `name`, `content_kind`, `sha256`, `title`, `doc_number`, `revision` and date, `size_bytes`,
  `media` (length, size in pixels, pages), `properties` (everything the file says about itself, never where it was
  taken), `locations` (each copy's place, path, owner and dates), `access` (who may open it), `older_versions` and
  `newer_versions`, `links` to other files, `processing` (its steps, its level, and what made its transcript), and its
  `audio`, `transcript`, `chapters` and `figures`.
- `passage`: a piece of an item: the slide it shows (`slide_ref`), the slide's text the first time it appears, what was
  said (`spoken_text`) and by whom (`speaker`), its time (`start_s`, `end_s`) or page, and the item's details again, so
  each passage stands on its own. In a recording kept as sound, `audio` names the file and the stretch to play:
  `{"file", "start_s", "end_s"}`.

Times are seconds from the start of the recording. Dates are ISO 8601.
"""


@dataclass(frozen=True)
class ExportSummary:
    items: int
    passages: int
    unique_slides: int
    deduplicated_slide_uses: int
    deduplicated_file_copies: int
    superseded_passages_skipped: int


@dataclass(frozen=True)
class ExportLocation:
    place: str
    path: str
    owner: str | None
    created_at: str | None = None
    modified_at: str | None = None


@dataclass(frozen=True)
class ExportSlide:
    slide_id: int
    phash: str
    origin_content_id: int
    origin_name: str
    page_number: int | None
    clean_text: str
    notes: str
    appearances_in_export: int
    image: str | None = None  # the slide's picture in a bundle, such as "slides/14.webp"; None in a text-only export


@dataclass(frozen=True)
class ExportAudio:
    """Where a passage is heard: a stretch of its recording's sound file in the bundle."""
    file: str
    start_s: float | None
    end_s: float | None


@dataclass(frozen=True)
class ExportPassage:
    piece_id: int
    content_id: int
    content_kind: str
    name: str
    slide_ref: int | None
    page_number: int | None
    start_s: float | None
    end_s: float | None
    speaker: str | None
    slide_text: str
    slide_text_omitted_duplicate: bool
    spoken_text: str
    exact_codes: list[str]
    where: str
    link: str
    audio: ExportAudio | None = None


@dataclass(frozen=True)
class ExportVersion:
    content_id: int
    name: str
    revision: str | None


@dataclass(frozen=True)
class ExportLink:
    """A link to another file the viewer may open: what kind, how strong, why, and which way it points."""
    kind: str
    content_id: int
    name: str
    strength: float
    why: str
    direction: Literal["to", "from", "both"]


@dataclass(frozen=True)
class ExportFigure:
    page_number: int
    image: str
    width: int
    height: int


@dataclass(frozen=True)
class ExportItem:
    content_id: int
    name: str
    content_kind: str
    sha256: str
    doc_number: str | None
    revision: str | None
    source_date: str | None
    date_source: str
    owners: list[str]
    authors: list[str]
    places: list[str]
    locations: list[ExportLocation]
    passages: list[ExportPassage]
    title: str | None = None
    size_bytes: int | None = None
    media: dict[str, Any] = field(default_factory=dict)  # length, size in pixels, pages and the like
    properties: dict[str, Any] = field(default_factory=dict)  # what the file says about itself
    access: list[str] = field(default_factory=list)  # who may open it: the names in its places' access lists
    older_versions: list[ExportVersion] = field(default_factory=list)
    newer_versions: list[ExportVersion] = field(default_factory=list)
    links: list[ExportLink] = field(default_factory=list)
    processing: dict[str, Any] = field(default_factory=dict)  # its steps, level, and what made its transcript
    audio: str | None = None  # in a bundle: the recording's speech, such as "audio/12.opus"
    transcript: str | None = None
    chapters: str | None = None
    figures: list[ExportFigure] = field(default_factory=list)


@dataclass(frozen=True)
class CleanCorpus:
    exported_at: str
    principals_scope: list[str]
    summary: ExportSummary
    slides: list[ExportSlide]
    items: list[ExportItem]


def build_clean_corpus(
    catalogue: Catalogue,
    *,
    principals: frozenset[str] | set[str],
    filters: SearchFilters | None = None,
    include_older_versions: bool = False,
) -> CleanCorpus:
    """Build the deduplicated, permission-checked corpus from Postgres, as text: it names no media."""
    corpus, _ = _build(catalogue, principals, filters, include_older_versions, data_dir=None)
    return corpus


def write_bundle(
    catalogue: Catalogue,
    target: Path | IO[bytes],
    *,
    data_dir: Path,
    principals: frozenset[str] | set[str],
    filters: SearchFilters | None = None,
    include_older_versions: bool = False,
) -> CleanCorpus:
    """Write the corpus as a zip to `target`: `corpus.jsonl` and `corpus.md`, a README, and the media they name by
    relative path: each unique slide's picture once (a PDF page is drawn into `data_dir`, the app's data folder, if it
    was not yet), the figures in documents, each level-B recording's speech as sound, and the transcripts. Only what
    `principals` may open goes in, as in the text formats. Returns the corpus."""
    corpus, media = _build(catalogue, principals, filters, include_older_versions, data_dir=data_dir)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("README.md", BUNDLE_README)
        bundle.writestr("corpus.jsonl", format_clean_export(corpus, "jsonl"))
        bundle.writestr("corpus.md", format_clean_export(corpus, "markdown"))
        for name, source in sorted(media.items()):
            packed = zipfile.ZIP_STORED if source.suffix.lower() in _ALREADY_PACKED else zipfile.ZIP_DEFLATED
            bundle.write(source, name, compress_type=packed)
    return corpus


def _build(
    catalogue: Catalogue,
    principals: frozenset[str] | set[str],
    filters: SearchFilters | None,
    include_older_versions: bool,
    *,
    data_dir: Path | None,
) -> tuple[CleanCorpus, dict[str, Path]]:
    """The corpus, and with `data_dir` the media a bundle holds, by their path in it."""
    media_files: dict[str, Path] = {}
    active_filters = filters or SearchFilters(include_older_versions=include_older_versions)
    keep_older = bool(include_older_versions or active_filters.include_older_versions)
    allowed = sorted(set(principals) | {"*"})
    conn = catalogue.connection

    open_places = {
        row[0]
        for row in conn.execute("SELECT name FROM places WHERE acl_principals && %s::text[]", (allowed,))
    }
    wanted_places: set[str] | None = None
    if active_filters.places:
        wanted_places = {p for p in active_filters.places if p in open_places}
        if not wanted_places:
            empty = ExportSummary(0, 0, 0, 0, 0, 0)
            return CleanCorpus(datetime.now(UTC).isoformat(), allowed, empty, [], []), {}

    open_contents = {
        row[0]
        for row in conn.execute(
            "SELECT content_id FROM content_access WHERE allowed_principals && %s::text[]",
            (allowed,),
        )
    }
    if not open_contents:
        empty = ExportSummary(0, 0, 0, 0, 0, 0)
        return CleanCorpus(datetime.now(UTC).isoformat(), allowed, empty, [], []), {}

    # Load all permitted pieces in deterministic content + ordinal order.
    rows = conn.execute(
        "SELECT p.id, p.content_id, c.kind, c.sha256, p.ordinal, p.slide_id, p.page_number, "
        "p.start_s, p.end_s, p.speaker, p.slide_text, p.spoken_text, p.exact_codes, "
        "p.source_date, p.date_source, p.superseded_in "
        "FROM pieces p "
        "JOIN piece_access pa ON pa.piece_id = p.id "
        "JOIN contents c ON c.id = p.content_id "
        "WHERE pa.allowed_principals && %s::text[] AND p.content_id = ANY(%s) "
        "ORDER BY p.content_id, p.ordinal",
        (allowed, sorted(open_contents)),
    ).fetchall()

    # Load active file provenance in permitted places for open contents.
    file_rows = conn.execute(
        "SELECT f.content_id, pl.name, pl.kind, f.path, f.owner, f.author, f.doc_number, f.created_at, f.modified_at, "
        "f.title FROM files f JOIN places pl ON pl.id = f.place_id "
        "WHERE f.content_id = ANY(%s) AND f.state IN ('active', 'compressed') AND pl.name = ANY(%s) "
        "ORDER BY (pl.kind = 'app'), pl.name, f.path",
        (sorted(open_contents), sorted(open_places)),
    ).fetchall()

    files_by_content: dict[int, list[tuple]] = defaultdict(list)  # place, its kind, path, owner, author, doc number,
    for cid, *details in file_rows:                                  # created, modified and title, for each copy
        files_by_content[cid].append(tuple(details))

    superseded_skipped = 0
    kept_rows: list[tuple] = []
    for row in rows:
        (
            piece_id, content_id, kind, sha256, ordinal, slide_id, page_number,
            start_s, end_s, speaker, slide_text, spoken_text, exact_codes,
            source_date, date_source, superseded_in,
        ) = row
        if active_filters.kinds and kind not in active_filters.kinds:
            continue
        if active_filters.after and (source_date is None or source_date.date() < active_filters.after):
            continue
        if active_filters.before and (source_date is None or source_date.date() > active_filters.before):
            continue
        if wanted_places is not None:
            content_places = {entry[0] for entry in files_by_content.get(content_id, [])}
            if not (content_places & wanted_places):
                continue
        if not keep_older and superseded_in is not None and superseded_in in open_contents:
            superseded_skipped += 1
            continue
        kept_rows.append(row)

    # Collect unique slides referenced by kept passages, stripping repeated template headers/footers per origin deck.
    slide_counts: dict[int, int] = defaultdict(int)
    for row in kept_rows:
        if row[5] is not None:
            slide_counts[row[5]] += 1

    clean_slide_texts: dict[int, str] = {}
    slides_out: list[ExportSlide] = []
    origin_templates: dict[int, dict[int, str]] = {}
    for sid in sorted(slide_counts):
        slide = catalogue.get_slide(sid)
        if slide.origin_source_id not in origin_templates:
            origin_slides = [catalogue.get_slide(i) for i in catalogue.slides_of_source(slide.origin_source_id)]
            origin_templates[slide.origin_source_id] = without_template(origin_slides) if origin_slides else {}
        clean = origin_templates[slide.origin_source_id].get(sid, slide.read_text or slide.text)
        clean_slide_texts[sid] = clean
        # Never leak the filename of an origin source that the caller may not open!
        origin_name = (
            catalogue.source(slide.origin_source_id).path.name
            if slide.origin_source_id in open_contents
            else "shared-slide"
        )
        origin_cid = slide.origin_source_id if slide.origin_source_id in open_contents else 0
        phash_hex = f"{slide.phash & ((1 << 64) - 1):016x}"
        image = None
        if data_dir is not None and (picture := slide_picture(catalogue, sid, data_dir)) is not None:
            image = f"slides/{sid}{picture.suffix}"
            media_files[image] = picture
        slides_out.append(
            ExportSlide(
                slide_id=sid,
                phash=phash_hex,
                origin_content_id=origin_cid,
                origin_name=origin_name,
                page_number=slide.page_number,
                clean_text=clean,
                notes=slide.notes or "",
                appearances_in_export=slide_counts[sid],
                image=image,
            )
        )

    # Group passages into deduplicated ExportItems and omit duplicate slide_text on repeat uses of the same slide_id.
    emitted_slides: set[int] = set()
    dedup_slide_uses = 0
    dedup_file_copies = 0
    by_content_rows: dict[int, list[tuple]] = defaultdict(list)
    for row in kept_rows:
        by_content_rows[row[1]].append(row)

    exported = sorted(by_content_rows)
    details = _stored_details(conn, exported)
    access = _access(conn, exported)
    older_versions, newer_versions = _versions(conn, exported, open_contents, open_places)
    links = _links(conn, exported, open_contents, open_places)
    processing = _processing(conn, exported)
    figure_rows = _figures(conn, exported) if data_dir is not None else {}

    items_out: list[ExportItem] = []
    for content_id in sorted(by_content_rows):
        c_rows = by_content_rows[content_id]
        kind = c_rows[0][2]
        sha256 = c_rows[0][3]
        src_name = catalogue.source(content_id).path.name
        revision, doc_date, date_source = catalogue.document_dates(content_id).get(
            content_id, (None, None, "unknown")
        )

        raw_files = files_by_content.get(content_id, [])
        storage_files = [entry for entry in raw_files if entry[1] != "app"]
        chosen_files = storage_files if storage_files else raw_files
        if len(storage_files) > 1:
            dedup_file_copies += len(storage_files) - 1

        locations = [
            ExportLocation(
                place=pl_name,
                path=f_path if pl_name != APP_PLACE else src_name,
                owner=(owner or "").strip() or None,
                created_at=created.astimezone(UTC).isoformat() if created else None,
                modified_at=modified.astimezone(UTC).isoformat() if modified else None,
            )
            for pl_name, _pl_kind, f_path, owner, _author, _doc_num, created, modified, _title in chosen_files
        ]
        size_bytes, media_info = _media_info(catalogue, content_id, details, chosen_files)
        audio = transcript = chapters = None
        figures: list[ExportFigure] = []
        if data_dir is not None:
            audio, transcript, chapters = _package_files(catalogue, content_id, media_files)
            figures = _figure_files(content_id, figure_rows.get(content_id, []), media_files)
        places = sorted({loc.place for loc in locations})
        owners = sorted({loc.owner for loc in locations if loc.owner})
        authors = sorted({(entry[4] or "").strip() for entry in chosen_files if (entry[4] or "").strip()})
        doc_number = next((entry[5] for entry in chosen_files if entry[5]), None)

        passages_out: list[ExportPassage] = []
        for row in c_rows:
            (
                piece_id, _cid, _kind, _sha, _ordinal, slide_id, page_number,
                start_s, end_s, speaker, slide_text, spoken_text, exact_codes,
                _sdate, _dsource, _sup,
            ) = row
            omitted_dup = False
            out_slide_text = slide_text
            if slide_id is not None:
                if slide_id in emitted_slides:
                    omitted_dup = True
                    out_slide_text = ""
                    dedup_slide_uses += 1
                else:
                    emitted_slides.add(slide_id)
                    out_slide_text = slide_text or clean_slide_texts.get(slide_id, "")

            where = _where(kind, page_number, start_s)
            link = (
                f"#/library/{content_id}?t={time_param(start_s or 0.0)}"
                if kind == "recording"
                else f"#/library/{content_id}?page={page_number}"
            )
            passages_out.append(
                ExportPassage(
                    piece_id=piece_id,
                    content_id=content_id,
                    content_kind=kind,
                    name=src_name,
                    slide_ref=slide_id,
                    page_number=page_number,
                    start_s=start_s,
                    end_s=end_s,
                    speaker=speaker,
                    slide_text=out_slide_text,
                    slide_text_omitted_duplicate=omitted_dup,
                    spoken_text=spoken_text,
                    exact_codes=list(exact_codes or []),
                    where=where,
                    link=link,
                    audio=ExportAudio(audio, start_s, end_s) if audio and start_s is not None else None,
                )
            )

        items_out.append(
            ExportItem(
                content_id=content_id,
                name=src_name,
                content_kind=kind,
                sha256=sha256,
                doc_number=doc_number,
                revision=revision,
                source_date=doc_date.isoformat() if doc_date is not None else None,
                date_source=date_source,
                owners=owners,
                authors=authors,
                places=places,
                locations=locations,
                passages=passages_out,
                title=next((entry[8] for entry in chosen_files if entry[8]), None),
                size_bytes=size_bytes,
                media={key: value for key, value in media_info.items() if key not in _MEDIA_LEFT_OUT},
                properties=dict(media_info.get("properties") or {}),
                access=access.get(content_id, []),
                older_versions=older_versions.get(content_id, []),
                newer_versions=newer_versions.get(content_id, []),
                links=links.get(content_id, []),
                processing=processing.get(content_id, {}),
                audio=audio,
                transcript=transcript,
                chapters=chapters,
                figures=figures,
            )
        )

    summary = ExportSummary(
        items=len(items_out),
        passages=sum(len(item.passages) for item in items_out),
        unique_slides=len(slides_out),
        deduplicated_slide_uses=dedup_slide_uses,
        deduplicated_file_copies=dedup_file_copies,
        superseded_passages_skipped=superseded_skipped,
    )
    return CleanCorpus(
        exported_at=datetime.now(UTC).isoformat(),
        principals_scope=allowed,
        summary=summary,
        slides=slides_out,
        items=items_out,
    ), media_files


def _stored_details(conn, content_ids: list[int]) -> dict[int, tuple[int | None, dict[str, Any]]]:
    """Each content's size, and its media details as the scan stored them."""
    return {cid: (size_bytes, media or {}) for cid, size_bytes, media in conn.execute(
        "SELECT id, size_bytes, media_info FROM contents WHERE id = ANY(%s)", (content_ids,))}


def _media_info(catalogue: Catalogue, content_id: int, details: dict[int, tuple[int | None, dict[str, Any]]],
                chosen_files: list[tuple]) -> tuple[int | None, dict[str, Any]]:
    """A content's size and media details. A file never scanned, such as one added in the app, or scanned before its
    properties were kept, is read now from a copy that is still there; nothing is stored."""
    size_bytes, stored = details.get(content_id, (None, {}))
    if stored.get("v") == MEDIA_INFO_VERSION:
        return size_bytes, stored
    candidates = [Path(entry[2]) for entry in chosen_files]
    try:
        candidates.append(catalogue.source(content_id).path)
    except KeyError:
        pass
    present = next((path for path in candidates if path.is_file()), None)
    return size_bytes, (inspect_media(present, content_kind(present)) if present is not None else stored)


def _access(conn, content_ids: list[int]) -> dict[int, list[str]]:
    """Who may open each content: the names in the access lists of the places that hold it."""
    return {cid: sorted(names or []) for cid, names in conn.execute(
        "SELECT content_id, allowed_principals FROM content_access WHERE content_id = ANY(%s)", (content_ids,))}


def _names(conn, content_ids: set[int], open_places: set[str]) -> dict[int, tuple[str, str | None]]:
    """Each content's file name and revision, from a copy in a place the viewer may open, a scanned place first."""
    rows = conn.execute(
        "SELECT DISTINCT ON (f.content_id) f.content_id, f.path, f.revision FROM files f "
        "JOIN places pl ON pl.id = f.place_id WHERE f.content_id = ANY(%s) AND f.state IN ('active', 'compressed') "
        "AND pl.name = ANY(%s) ORDER BY f.content_id, (pl.kind = 'app'), pl.name, f.path",
        (sorted(content_ids), sorted(open_places)))
    return {cid: (Path(path).name, revision) for cid, path, revision in rows}


def _versions(conn, content_ids: list[int], open_contents: set[int], open_places: set[str],
              ) -> tuple[dict[int, list[ExportVersion]], dict[int, list[ExportVersion]]]:
    """Each content's older and newer versions, those the viewer may open."""
    rows = conn.execute("SELECT older_id, newer_id FROM content_versions WHERE older_id = ANY(%s) OR newer_id = ANY(%s)",
                        (content_ids, content_ids)).fetchall()
    pairs = sorted((older, newer) for older, newer in rows if older in open_contents and newer in open_contents)
    names = _names(conn, {cid for pair in pairs for cid in pair}, open_places)
    older_of: dict[int, list[ExportVersion]] = defaultdict(list)
    newer_of: dict[int, list[ExportVersion]] = defaultdict(list)
    for older, newer in pairs:
        if older in names and newer in names:
            older_of[newer].append(ExportVersion(older, *names[older]))
            newer_of[older].append(ExportVersion(newer, *names[newer]))
    return older_of, newer_of


def _links(conn, content_ids: list[int], open_contents: set[int], open_places: set[str]) -> dict[int, list[ExportLink]]:
    """Each content's links to other files the viewer may open, from the relations ffdrive works out between files:
    the strongest of each kind and way, strongest first. A link between two copies of one content is left out."""
    rows = [row for row in conn.execute(
        "SELECT fa.content_id, fb.content_id, r.kind, r.strength, r.evidence FROM relations r "
        "JOIN files fa ON fa.id = r.from_file JOIN files fb ON fb.id = r.to_file "
        "WHERE fa.content_id = ANY(%s) OR fb.content_id = ANY(%s)", (content_ids, content_ids))
        if row[0] in open_contents and row[1] in open_contents and row[0] != row[1]]
    names = _names(conn, {cid for row in rows for cid in row[:2]}, open_places)
    wanted = set(content_ids)
    best: dict[int, dict[tuple[int, str, str], ExportLink]] = defaultdict(dict)
    for one, other, kind, strength, why in rows:
        directed = kind in DIRECTED
        for here, there, direction in ((one, other, "to" if directed else "both"),
                                       (other, one, "from" if directed else "both")):
            if here not in wanted or there not in names:
                continue
            key = (there, kind, direction)
            if key not in best[here] or strength > best[here][key].strength:
                best[here][key] = ExportLink(kind, there, names[there][0], round(float(strength), 2), why, direction)
    return {cid: sorted(found.values(), key=lambda link: (-link.strength, link.kind, link.content_id))
            for cid, found in best.items()}


def _processing(conn, content_ids: list[int]) -> dict[int, dict[str, Any]]:
    """How each content was processed, as recorded: the steps done, the level its package keeps, and what made its
    transcript (subtitles, a file next to it, or speech to text and its model)."""
    found: dict[int, dict[str, Any]] = defaultdict(dict)
    for cid, step in conn.execute(
            "SELECT content_id, step FROM steps WHERE content_id = ANY(%s) ORDER BY content_id, step", (content_ids,)):
        found[cid].setdefault("steps", []).append(step)
    for cid, step, data in conn.execute(
            "SELECT DISTINCT ON (content_id, step) content_id, step, data FROM process_log WHERE content_id = ANY(%s) "
            "AND ((step = 'speech' AND event = 'transcript') OR (step = 'package' AND event = 'package')) "
            "ORDER BY content_id, step, id DESC", (content_ids,)):
        if step == "package" and data.get("level"):
            found[cid]["level"] = data["level"]
        elif step == "speech":
            found[cid]["transcript"] = {key: data[key] for key in ("source", "model", "file") if data.get(key)}
    return dict(found)


def _figures(conn, content_ids: list[int]) -> dict[int, list[tuple[int, str, int, int]]]:
    """Each content's figures: page, picture, width and height, in page order."""
    found: dict[int, list[tuple[int, str, int, int]]] = defaultdict(list)
    for cid, page, image_path, width, height in conn.execute(
            "SELECT content_id, page_number, image_path, width, height FROM figures WHERE content_id = ANY(%s) "
            "ORDER BY content_id, page_number, id", (content_ids,)):
        found[cid].append((page, image_path, width, height))
    return found


def _package_files(catalogue: Catalogue, content_id: int, media_files: dict[str, Path],
                   ) -> tuple[str | None, str | None, str | None]:
    """The sound, transcript and chapters a content's package holds, by their path in the bundle, each added to
    `media_files`; None for one it does not hold."""
    found = catalogue.package_of(content_id)
    named: list[str | None] = []
    for file_name, bundle_name in ((AUDIO, f"audio/{content_id}{Path(AUDIO).suffix}"),
                                   ("transcript.vtt", f"transcripts/{content_id}.vtt"),
                                   ("chapters.vtt", f"transcripts/{content_id}.chapters.vtt")):
        source = found[0] / file_name if found is not None else None
        if source is not None and source.is_file():
            media_files[bundle_name] = source
            named.append(bundle_name)
        else:
            named.append(None)
    audio, transcript, chapters = named
    return audio, transcript, chapters


def _figure_files(content_id: int, rows: list[tuple[int, str, int, int]], media_files: dict[str, Path],
                  ) -> list[ExportFigure]:
    """A content's figures whose pictures are still there, by their path in the bundle, each added to `media_files`."""
    figures: list[ExportFigure] = []
    for number, (page, image_path, width, height) in enumerate(rows, start=1):
        source = Path(image_path)
        if source.is_file():
            name = f"figures/{content_id}-p{page}-{number}{source.suffix}"
            media_files[name] = source
            figures.append(ExportFigure(page, name, width, height))
    return figures


def export_summary(
    catalogue: Catalogue,
    *,
    principals: frozenset[str] | set[str],
    filters: SearchFilters | None = None,
    include_older_versions: bool = False,
) -> ExportSummary:
    return build_clean_corpus(
        catalogue, principals=principals, filters=filters, include_older_versions=include_older_versions
    ).summary


def format_clean_export(corpus: CleanCorpus, fmt: TextFormat = "jsonl") -> str:
    """Serialize `corpus` into JSONL, JSON, or Markdown. A bundle is a zip, written by `write_bundle`."""
    if fmt == "json":
        return json.dumps(asdict(corpus), indent=2, ensure_ascii=False) + "\n"
    if fmt == "jsonl":
        lines = [
            json.dumps(
                {
                    "type": "meta",
                    "exported_at": corpus.exported_at,
                    "principals_scope": corpus.principals_scope,
                    "summary": asdict(corpus.summary),
                },
                ensure_ascii=False,
            )
        ]
        for slide in corpus.slides:
            lines.append(json.dumps({"type": "slide", **asdict(slide)}, ensure_ascii=False))
        for item in corpus.items:
            details = {key: value for key, value in asdict(item).items() if key != "passages"}
            lines.append(json.dumps({"type": "item", **details}, ensure_ascii=False))
            provenance = {
                "content_id": item.content_id,
                "name": item.name,
                "content_kind": item.content_kind,
                "sha256": item.sha256,
                "doc_number": item.doc_number,
                "revision": item.revision,
                "source_date": item.source_date,
                "date_source": item.date_source,
                "owners": item.owners,
                "authors": item.authors,
                "places": item.places,
                "locations": [asdict(loc) for loc in item.locations],
            }
            for passage in item.passages:
                lines.append(
                    json.dumps(
                        {
                            "type": "passage",
                            "piece_id": passage.piece_id,
                            **provenance,
                            "slide_ref": passage.slide_ref,
                            "page_number": passage.page_number,
                            "start_s": passage.start_s,
                            "end_s": passage.end_s,
                            "speaker": passage.speaker,
                            "slide_text": passage.slide_text,
                            "slide_text_omitted_duplicate": passage.slide_text_omitted_duplicate,
                            "spoken_text": passage.spoken_text,
                            "exact_codes": passage.exact_codes,
                            "where": passage.where,
                            "link": passage.link,
                            "audio": asdict(passage.audio) if passage.audio else None,
                        },
                        ensure_ascii=False,
                    )
                )
        return "\n".join(lines) + "\n"
    if fmt == "markdown":
        s = corpus.summary
        out = [
            "# Clean Data Export (ffdrive)",
            "",
            f"- **Exported at:** {corpus.exported_at}",
            f"- **Permissions scope:** `{', '.join(corpus.principals_scope)}`",
            f"- **Items:** {s.items} ({s.deduplicated_file_copies} duplicate file copies collapsed)",
            f"- **Passages:** {s.passages} ({s.superseded_passages_skipped} older-revision passages skipped)",
            f"- **Unique slides:** {s.unique_slides} ({s.deduplicated_slide_uses} repeated slide appearances deduplicated)",
            "",
        ]
        if corpus.slides:
            out.append("## Canonical Slides (Template-Stripped, Emitted Once)")
            out.append("")
            for slide in corpus.slides:
                out.append(f"### Slide #{slide.slide_id} ({slide.origin_name}, p. {slide.page_number or '?'})")
                if slide.image:
                    out.append(f"![Slide {slide.slide_id}]({slide.image})")
                if slide.clean_text:
                    out.append(slide.clean_text)
                if slide.notes:
                    out.append(f"\n*Speaker notes:* {slide.notes}")
                out.append("")
        for item in corpus.items:
            out.append(f"## {item.name} (`{item.content_kind}`)")
            meta = [f"places: {', '.join(item.places) or 'none'}"]
            if item.doc_number:
                meta.append(f"doc: {item.doc_number}")
            if item.revision:
                meta.append(f"rev: {item.revision}")
            if item.source_date:
                meta.append(f"date: {item.source_date} ({item.date_source})")
            if item.owners:
                meta.append(f"owners: {', '.join(item.owners)}")
            if item.authors:
                meta.append(f"authors: {', '.join(item.authors)}")
            out.append(f"- **Provenance:** {' | '.join(meta)}")
            for loc in item.locations:
                owner_part = f" (owner: {loc.owner})" if loc.owner else ""
                out.append(f"  - `{loc.place}`: `{loc.path}`{owner_part}")
            out.extend(_markdown_details(item))
            out.append("")
            for p in item.passages:
                slide_tag = (
                    f" [see canonical Slide #{p.slide_ref}]"
                    if p.slide_text_omitted_duplicate and p.slide_ref is not None
                    else (f" [Slide #{p.slide_ref}]" if p.slide_ref is not None else "")
                )
                speaker_tag = f" ({p.speaker})" if p.speaker else ""
                out.append(f"### {p.where}{slide_tag}{speaker_tag} — `{p.link}`")
                if p.slide_text:
                    out.append(p.slide_text)
                if p.spoken_text:
                    out.append(f"> {p.spoken_text}" if p.slide_text else p.spoken_text)
                if p.audio and p.audio.start_s is not None:
                    stretch = f"{p.audio.start_s:g},{p.audio.end_s:g}" if p.audio.end_s is not None else f"{p.audio.start_s:g}"
                    out.append(f"[Listen from {clock(p.audio.start_s)}]({p.audio.file}#t={stretch})")
                out.append("")
        return "\n".join(out).rstrip() + "\n"
    raise ValueError(f"unknown export format: {fmt}")


def _markdown_details(item: ExportItem) -> list[str]:
    """The lines about an item beyond its provenance: its title, size and length, versions, links and media."""
    lines: list[str] = []
    facts = [f"title: {item.title}"] if item.title else []
    if item.size_bytes is not None:
        facts.append(f"size: {size(item.size_bytes)}")
    if item.media.get("duration_s"):
        facts.append(f"length: {clock(item.media['duration_s'])}")
    if item.media.get("pages"):
        facts.append(f"pages: {item.media['pages']}")
    if facts:
        lines.append(f"- **Details:** {' | '.join(facts)}")
    if item.properties:
        lines.append("- **Properties:** " + " | ".join(f"{name}: {value}" for name, value in item.properties.items()))
    if item.older_versions or item.newer_versions:
        versions = [f"older: {v.name}" for v in item.older_versions] + [f"newer: {v.name}" for v in item.newer_versions]
        lines.append(f"- **Versions:** {' | '.join(versions)}")
    if item.links:
        lines.append("- **Links:** " + " | ".join(f"{link.kind} {link.direction} {link.name} ({link.why})"
                                                   for link in item.links))
    if item.audio:
        lines.append(f"- **Sound:** [{item.audio}]({item.audio})")
    if item.transcript:
        lines.append(f"- **Transcript:** [{item.transcript}]({item.transcript})")
    lines.extend(f"- ![Figure on page {figure.page_number}]({figure.image})" for figure in item.figures)
    return lines


def _where(kind: str, page_number: int | None, start_s: float | None) -> str:
    if kind == "recording":
        seconds = int(start_s or 0)
        moment = f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
        return f"{moment}, slide {page_number}" if page_number is not None else moment
    return f"{'slide' if kind == 'pptx' else 'page'} {page_number}"
