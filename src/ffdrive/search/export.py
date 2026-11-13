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
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from ffdrive.core.catalogue import APP_PLACE, Catalogue
from ffdrive.engines.search_index.interface import SearchFilters
from ffdrive.processing.library import time_param
from ffdrive.processing.versions import without_template

ExportFormat = Literal["jsonl", "json", "markdown"]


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
    """Build the deduplicated, permission-checked corpus from Postgres."""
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
            return CleanCorpus(datetime.now(UTC).isoformat(), allowed, empty, [], [])

    open_contents = {
        row[0]
        for row in conn.execute(
            "SELECT content_id FROM content_access WHERE allowed_principals && %s::text[]",
            (allowed,),
        )
    }
    if not open_contents:
        empty = ExportSummary(0, 0, 0, 0, 0, 0)
        return CleanCorpus(datetime.now(UTC).isoformat(), allowed, empty, [], [])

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
        "SELECT f.content_id, pl.name, pl.kind, f.path, f.owner, f.author, f.doc_number "
        "FROM files f JOIN places pl ON pl.id = f.place_id "
        "WHERE f.content_id = ANY(%s) AND f.state = 'active' AND pl.name = ANY(%s) "
        "ORDER BY (pl.kind = 'app'), pl.name, f.path",
        (sorted(open_contents), sorted(open_places)),
    ).fetchall()

    files_by_content: dict[int, list[tuple[str, str, str, str | None, str | None, str | None]]] = defaultdict(list)
    for cid, pl_name, pl_kind, f_path, owner, author, doc_num in file_rows:
        files_by_content[cid].append((pl_name, pl_kind, f_path, owner, author, doc_num))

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
            )
        )

    # Group passages into deduplicated ExportItems and omit duplicate slide_text on repeat uses of the same slide_id.
    emitted_slides: set[int] = set()
    dedup_slide_uses = 0
    dedup_file_copies = 0
    by_content_rows: dict[int, list[tuple]] = defaultdict(list)
    for row in kept_rows:
        by_content_rows[row[1]].append(row)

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
            )
            for pl_name, _pl_kind, f_path, owner, _author, _doc_num in chosen_files
        ]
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
    )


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


def format_clean_export(corpus: CleanCorpus, fmt: ExportFormat = "jsonl") -> str:
    """Serialize `corpus` into JSONL, JSON, or Markdown."""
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
                out.append("")
        return "\n".join(out).rstrip() + "\n"
    raise ValueError(f"unknown export format: {fmt}")


def _where(kind: str, page_number: int | None, start_s: float | None) -> str:
    if kind == "recording":
        seconds = int(start_s or 0)
        moment = f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
        return f"{moment}, slide {page_number}" if page_number is not None else moment
    return f"{'slide' if kind == 'pptx' else 'page'} {page_number}"
