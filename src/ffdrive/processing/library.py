"""What the app shows: the processed files, one file read in order, and removing a file's results."""

from __future__ import annotations

import json
import math
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.kinds import PAGED_KINDS
from ffdrive.core.models import ScreenKind, SourceRecord
from ffdrive.processing.package import find_package, read_report
from ffdrive.storage.scan import revision_from_name
from ffdrive.core.words import UNREAD_FLAG
from ffdrive.processing.versions import SlideDiffEntry, rebuild_version_links


@dataclass(frozen=True)
class _Known:
    """What the catalogue says about the files in the library, looked up once for all of them."""

    places: dict[int, list[str]]
    partly_read: dict[int, int]
    moving: set[int]
    dated: dict[int, tuple[str | None, datetime | None, str]]


def _known(catalogue: Catalogue, content_id: int | None = None) -> _Known:
    return _Known(catalogue.place_names_by_content(content_id), catalogue.partly_read_counts(UNREAD_FLAG, content_id),
                  catalogue.motion_warnings(content_id), catalogue.document_dates(content_id))


def list_items(catalogue: Catalogue, out_dir: Path) -> list[dict]:
    """Every file in the catalogue, newest first, with what the library shows about it."""
    known = _known(catalogue)
    return [_row(catalogue, src, known, out_dir) for src in reversed(catalogue.sources())]


def _length(row: dict) -> tuple[int, float] | None:
    """A file's length for sorting: a recording's time, then a paged file's pages; None while it has none."""
    value = row.get("duration_s") if row["kind"] == "recording" else row.get("pages")
    return None if value is None else (0 if row["kind"] == "recording" else 1, value)


def _saved(row: dict) -> float | None:
    """The share of a file saved by its smaller copy; None when it has none."""
    return None if row.get("size_after") is None or not row["size_before"] else 1 - row["size_after"] / row["size_before"]


SORT_KEYS = {  # the columns the library can be sorted by; "newest" is no column, the order it comes in
    "name": lambda row: row["name"].casefold(),
    "kind": lambda row: row["kind"],
    "length": _length,
    "before": lambda row: row["size_before"],
    "after": lambda row: row.get("size_after"),
    "saved": _saved,
}


def choose_items(rows: list[dict], *, q: str = "", kind: str | None = None, place: str | None = None,
                 sort: str = "newest", order: str = "asc") -> list[dict]:
    """The library's rows (as list_items gives them, newest first) whose name holds every word of `q`, of the `kind`
    and in the `place` given, sorted by the column `sort` names, ascending or descending. A row with no value in that
    column, such as a file with no smaller copy, comes last either way; ties keep the newest first."""
    words = q.casefold().split()
    chosen = [row for row in rows if all(word in row["name"].casefold() for word in words)
              and (kind is None or row["kind"] == kind) and (place is None or place in row["places"])]
    key = SORT_KEYS.get(sort)
    if key is None:
        return chosen
    known = [row for row in chosen if key(row) is not None]
    if sort == "length":  # recordings first either way, by time; then the paged files by pages, in the same direction
        sign = -1 if order == "desc" else 1
        known.sort(key=lambda row: (key(row)[0], sign * key(row)[1]))
    else:
        known.sort(key=key, reverse=order == "desc")  # stable either way: ties stay newest first
    return known + [row for row in chosen if key(row) is None]


def item_row(catalogue: Catalogue, source_id: int, out_dir: Path) -> dict:
    """One file's row in the library, the same as list_items gives it. Raises KeyError for a file not in it."""
    return _row(catalogue, catalogue.source(source_id), _known(catalogue, source_id), out_dir)


def _row(catalogue: Catalogue, src: SourceRecord, known: _Known, out_dir: Path) -> dict:
    item = {"id": src.id, "name": src.path.name, "kind": src.kind, "path": str(src.path),
            "size_before": src.size_bytes, "places": known.places.get(src.id, [])}
    if src.kind in PAGED_KINDS:
        item["pages"] = len(catalogue.slides_of_source(src.id))  # a deck's slides
        package = find_package(out_dir, src.path, src.sha256) if src.kind == "pdf" else None
        item["size_after"] = read_report(package, src.size_bytes).after_bytes if package else None  # a smaller copy
        # without LibreOffice, a deck's slide pictures were drawn from their text: say so where the deck is shown
        item["drawn_from_text"] = src.kind == "pptx" and any(
            entry.event == "text-only fallback" for entry in catalogue.last_run_log(src.id))
        revision, doc_date, date_source = known.dated.get(src.id, (None, None, "unknown"))
        item["revision"] = revision or revision_from_name(src.path.name)
        item["doc_date"], item["date_source"] = doc_date, date_source
    else:
        package = find_package(out_dir, src.path, src.sha256)
        manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8")) if package else None
        item["duration_s"] = manifest["source"]["duration_s"] if manifest else None
        item["size_after"] = read_report(package, src.size_bytes).after_bytes if package else None
        item["partly_read_slides"] = known.partly_read.get(src.id, 0)  # slides whose text leaves out what is drawn
        item["package_level"] = manifest.get("level") if manifest else None
        audio = manifest.get("audio") if manifest else None
        item["has_audio"] = bool(audio) and (package / audio).is_file()  # the speech kept as sound: Watch mode
        item["motion_warning"] = src.id in known.moving
    return item


def version_info(catalogue: Catalogue, content_id: int) -> dict:
    """A document as the version comparison names it."""
    src = catalogue.source(content_id)
    revision = catalogue.document_dates(content_id).get(content_id, (None, None, "unknown"))[0]
    return {"id": content_id, "name": src.path.name, "kind": src.kind,
            "revision": revision or revision_from_name(src.path.name),
            "pages": len(catalogue.slides_of_source(content_id))}


def diff_reply(catalogue: Catalogue, entry: SlideDiffEntry) -> dict:
    """One slide of a version comparison: its two sides, as the viewer shows them, and its words."""
    def side(slide_id: int | None) -> dict | None:
        if slide_id is None:
            return None
        slide = catalogue.get_slide(slide_id)
        return {"slide_id": slide_id, "page": slide.page_number, "image": f"/api/slides/{slide_id}/image",
                "text": slide.read_text if slide.read_text is not None else slide.text}

    return {"change": entry.change, "older": side(entry.older_slide_id), "newer": side(entry.newer_slide_id),
            "words": [{"op": op, "word": word, "number": number} for op, word, number in entry.word_tokens]}


def _overlap(start: float, end: float, section: dict) -> float:
    if end <= start:  # a sentence with no length: the section on screen at that moment
        return 1e-9 if section["start"] <= start < section["end"] else 0.0
    return min(end, section["end"]) - max(start, section["start"])


def recording_document(catalogue: Catalogue, recording_id: int) -> dict:
    """The recording in time order: one section per span on screen, with the sentences said meanwhile.
    Sentences said while no slide was on screen get sections of their own, in their place."""
    src = catalogue.source(recording_id)
    sections = [{"start": span.start_s, "end": span.end_s,
                 "kind": "slide" if span.kind is ScreenKind.SLIDE else "speaker_only",
                 "slide": _slide(catalogue, span.slide_id) if span.slide_id is not None else None,
                 "thumbnail": f"/api/thumbnails/{span.thumbnail.name}" if span.thumbnail else None,
                 "sentences": []}
                for span in catalogue.spans_for(recording_id)]
    shown = list(sections)
    for linked in catalogue.sentences_for(recording_id):
        s = linked.sentence
        entry = {"start": s.start_s, "end": s.end_s, "text": s.text, "unsure": s.unsure, "speaker": s.speaker}
        best = max(shown, key=lambda sec: _overlap(s.start_s, s.end_s, sec), default=None)
        if best is not None and _overlap(s.start_s, s.end_s, best) > 0:
            best["sentences"].append(entry)
        else:
            sections.append({"start": s.start_s, "end": s.end_s, "kind": "none", "slide": None, "thumbnail": None,
                             "sentences": [entry]})
    sections.sort(key=lambda sec: sec["start"])
    merged: list[dict] = []
    for sec in sections:  # sentences said in one stretch without a slide stay together
        if merged and sec["kind"] == "none" and merged[-1]["kind"] == "none":
            merged[-1]["end"] = sec["end"]
            merged[-1]["sentences"] += sec["sentences"]
        else:
            merged.append(sec)
    return {"id": recording_id, "name": src.path.name, "kind": "recording", "sections": merged}


def deck_document(catalogue: Catalogue, source_id: int) -> dict:
    """The pages of a file read page by page (a PDF, a document, a picture), or a deck's slides, in order, with their
    text and a deck slide's speaker notes."""
    src = catalogue.source(source_id)
    pages = []
    for slide_id in catalogue.slides_of_source(source_id):
        slide = catalogue.get_slide(slide_id)
        pages.append({"page": slide.page_number, "slide_id": slide_id, "text": slide.text, "notes": slide.notes,
                      "image": f"/api/slides/{slide_id}/image"})
    return {"id": source_id, "name": src.path.name, "kind": src.kind, "pages": pages}


def _slide(catalogue: Catalogue, slide_id: int) -> dict:
    slide = catalogue.get_slide(slide_id)
    origin = catalogue.source(slide.origin_source_id) if slide.page_number is not None else None
    source = ({"pdf": origin.path.name, "page": slide.page_number, "kind": origin.kind}  # a page, or a deck's slide
              if origin is not None else {"picture": True})
    partly = slide.unread_share is not None and slide.unread_share >= UNREAD_FLAG
    text = slide.read_text if slide.read_text is not None else slide.text  # the closer reading, where there is one
    return {"id": slide_id, "text": text, "image": f"/api/slides/{slide_id}/image", "source": source,
            "partly_read": partly, "notes": slide.notes}


def time_param(seconds: float) -> str:
    """A moment in a viewer link, written as the viewer's timeParam writes it: rounded up to a tenth of a second, so
    the link opens the section that starts there and never the one before it."""
    tenths = math.ceil(seconds * 10 - 1e-6)
    return str(tenths // 10) if tenths % 10 == 0 else f"{tenths // 10}.{tenths % 10}"


def slide_picture(catalogue: Catalogue, slide_id: int, data_dir: Path) -> Path | None:
    """A slide's picture: its own, or its page drawn once into the data folder. None when it has none, or the file
    it is a page of is gone."""
    slide = catalogue.get_slide(slide_id)
    if slide.image_path is not None and slide.image_path.exists():
        return slide.image_path
    if slide.page_number is None:
        return None
    origin = catalogue.source(slide.origin_source_id)
    cached = page_picture(data_dir, origin.sha256, slide.page_number)
    if cached.exists():
        return cached
    if origin.kind not in ("pdf", "document", "image") or not origin.path.exists():
        return None
    if origin.kind != "pdf":
        from ffdrive.processing.documents import page_picture_of  # here: documents uses this module

        return page_picture_of(origin, slide.page_number, data_dir)
    import cv2
    import pymupdf

    from ffdrive.processing.pdfs import render_page  # here: pdfs uses the modules that use this one

    with pymupdf.open(origin.path) as doc:
        picture = render_page(doc[slide.page_number - 1], 960)
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(cv2.imencode(".png", picture)[1].tobytes())
    return cached


def page_picture(data_dir: Path, sha256: str, page_number: int) -> Path:
    """Where the app keeps the picture of a page once drawn. Named after the file's content and the page, never the
    slide id: ids start again at 1 in a new catalogue, while the pictures stay."""
    return data_dir / "pages" / f"{sha256}-{page_number}.png"


def delete_results(catalogue: Catalogue, source_id: int, *, data_dir: Path, out_dir: Path) -> None:
    """Remove everything ffdrive made from one file. The file itself is never touched.

    Raises SourceInUseError for a file read page by page whose pages, such as a deck's slides, a processed recording
    shows.
    """
    from datetime import UTC, datetime

    from ffdrive.kg.service import reconcile_graph, sync_kg_file_relations
    from ffdrive.search.pieces import refresh_superseded  # here: pieces uses this module

    src = catalogue.source(source_id)
    pages = ([catalogue.get_slide(slide_id).page_number for slide_id in catalogue.slides_of_source(source_id)]
             if src.kind in PAGED_KINDS else [])

    data_dir = data_dir.resolve()
    with catalogue.transaction():
        neighbours = catalogue.version_neighbours(source_id)
        removed = catalogue.delete_source(source_id)
        if neighbours:  # an older version this one superseded is no longer superseded by it
            refresh_superseded(catalogue, neighbours)
        reconcile_graph(catalogue)
    for picture in removed:
        if picture.resolve().is_relative_to(data_dir):  # only ever ffdrive's own copies
            picture.unlink(missing_ok=True)
    rebuild_version_links(catalogue)  # its name in the app no longer links versions
    sync_kg_file_relations(catalogue, datetime.now(UTC))
    for page_number in pages:
        page_picture(data_dir, src.sha256, page_number).unlink(missing_ok=True)
    package = find_package(out_dir, src.path, src.sha256)  # a recording's package, a PDF's smaller copy, a document's
    if package is not None:
        shutil.rmtree(package)
    if src.kind == "recording":
        shutil.rmtree(data_dir / "work" / str(source_id), ignore_errors=True)
        for thumb in (data_dir / "thumbnails").glob(f"{source_id}-*.webp"):
            thumb.unlink()
