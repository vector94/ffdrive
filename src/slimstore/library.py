"""What the app shows: the processed files, one file read in order, and removing a file's results."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from slimstore.catalogue import Catalogue
from slimstore.documents import page_picture
from slimstore.kinds import PAGED_KINDS
from slimstore.models import ScreenKind, SourceRecord
from slimstore.package import find_package, read_report


def list_items(catalogue: Catalogue, out_dir: Path) -> list[dict]:
    """Every file in the catalogue, newest first, with what the library shows about it."""
    places = catalogue.place_names_by_content()
    return [_row(catalogue, src, places.get(src.id, []), out_dir) for src in reversed(catalogue.sources())]


def item_row(catalogue: Catalogue, source_id: int, out_dir: Path) -> dict:
    """One file's row in the library, the same as list_items gives it. Raises KeyError for a file not in it."""
    src = catalogue.source(source_id)
    return _row(catalogue, src, catalogue.place_names_by_content(source_id).get(source_id, []), out_dir)


def _row(catalogue: Catalogue, src: SourceRecord, places: list[str], out_dir: Path) -> dict:
    item = {"id": src.id, "name": src.path.name, "kind": src.kind, "path": str(src.path),
            "size_before": src.size_bytes, "places": places}
    if src.kind in PAGED_KINDS:
        item["pages"] = len(catalogue.slides_of_source(src.id))
    else:
        package = find_package(out_dir, src.path, src.sha256)
        manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8")) if package else None
        item["duration_s"] = manifest["source"]["duration_s"] if manifest else None
        item["size_after"] = read_report(package, src.size_bytes).after_bytes if package else None
    return item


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


def paged_document(catalogue: Catalogue, source_id: int) -> dict:
    """按页读取的文件（PDF、文档、图片）的各页，按页序，带着文字。"""
    src = catalogue.source(source_id)
    pages = []
    for slide_id in catalogue.slides_of_source(source_id):
        slide = catalogue.get_slide(slide_id)
        pages.append({"page": slide.page_number, "slide_id": slide_id, "text": slide.text,
                      "image": f"/api/slides/{slide_id}/image"})
    return {"id": source_id, "name": src.path.name, "kind": src.kind, "pages": pages}


def _slide(catalogue: Catalogue, slide_id: int) -> dict:
    slide = catalogue.get_slide(slide_id)
    if slide.page_number is not None:  # 某个文件的一页：哪个文件、什么类别、第几页
        origin = catalogue.source(slide.origin_source_id)
        source = {"file": origin.path.name, "kind": origin.kind, "page": slide.page_number}
    else:
        source = {"picture": True}
    return {"id": slide_id, "text": slide.text, "image": f"/api/slides/{slide_id}/image", "source": source}


def delete_results(catalogue: Catalogue, source_id: int, *, data_dir: Path, out_dir: Path) -> None:
    """Remove everything Slimstore made from one file. The file itself is never touched.

    按页读取的文件，只要有处理过的录像显示它的页，就抛出 SourceInUseError。
    """
    src = catalogue.source(source_id)
    pages = ([catalogue.get_slide(slide_id).page_number for slide_id in catalogue.slides_of_source(source_id)]
             if src.kind in PAGED_KINDS else [])
    data_dir = data_dir.resolve()
    for picture in catalogue.delete_source(source_id):
        if picture.resolve().is_relative_to(data_dir):  # only ever Slimstore's own copies
            picture.unlink(missing_ok=True)
    for page_number in pages:
        page_picture(data_dir, src.sha256, page_number).unlink(missing_ok=True)
    package = find_package(out_dir, src.path, src.sha256)
    if package is not None:
        shutil.rmtree(package)
    if src.kind == "recording":
        shutil.rmtree(data_dir / "work" / str(source_id), ignore_errors=True)
        for thumb in (data_dir / "thumbnails").glob(f"{source_id}-*.webp"):
            thumb.unlink()
