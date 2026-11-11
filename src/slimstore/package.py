"""Step 5: the level A smaller version of a recording: text, slides and a manifest that ties them together."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from slimstore.catalogue import Catalogue
from slimstore.models import ScreenKind
from slimstore.probe import MediaInfo


@dataclass(frozen=True)
class PackageReport:
    package_dir: Path
    before_bytes: int
    after_bytes: int

    @property
    def saved_share(self) -> float:
        return 1 - self.after_bytes / self.before_bytes


def _copy(src: Path, package_dir: Path, name: str) -> str:
    """Copy a file into the package and give its path inside the package."""
    dest = package_dir / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)
    return name


def _slide_entry(catalogue: Catalogue, recording_id: int, slide_id: int, times: list[list[float]],
                 package_dir: Path) -> dict:
    slide = catalogue.get_slide(slide_id)
    entry: dict = {"slide_id": slide_id}
    if slide.page_number is not None:
        entry["pdf"] = {"path": str(catalogue.source_path(slide.origin_source_id)), "page": slide.page_number}
    elif slide.image_path is not None:
        name = f"slides/{slide_id}{slide.image_path.suffix}"
        if slide.origin_source_id == recording_id:  # first seen here: the picture travels with this package
            entry["image"] = _copy(slide.image_path, package_dir, name)
        else:  # first seen in an earlier recording: its package carries the picture
            entry["recording"] = {"path": str(catalogue.source_path(slide.origin_source_id)), "image": name}
    entry["text"] = slide.text
    entry["spans"] = times
    return entry


def package_dir_for(info: MediaInfo, out_dir: Path) -> Path:
    """Where a recording's package goes: out_dir/<recording stem>.slim."""
    return out_dir / f"{info.path.stem}.slim"


def read_report(package_dir: Path, before_bytes: int) -> PackageReport:
    """The report for a package that was built earlier."""
    return PackageReport(package_dir, before_bytes, _size_of(package_dir))


def _size_of(folder: Path) -> int:
    return sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())


def build_level_a(catalogue: Catalogue, recording_id: int, info: MediaInfo, out_dir: Path) -> PackageReport:
    """Write out_dir/<recording stem>.slim with manifest.json, new slide pictures and speaker thumbnails."""
    package_dir = package_dir_for(info, out_dir)
    if package_dir.exists():
        shutil.rmtree(package_dir)
    package_dir.mkdir(parents=True)

    spans = catalogue.spans_for(recording_id)  # in time order
    times: dict[int, list[list[float]]] = {}  # slide id -> its spans, in order of first span
    for span in spans:
        if span.kind is ScreenKind.SLIDE and span.slide_id is not None:
            times.setdefault(span.slide_id, []).append([float(span.start_s), float(span.end_s)])

    manifest = {
        "level": "A",
        "source": {"name": info.path.name, "size_bytes": info.size_bytes, "sha256": info.sha256,
                   "duration_s": float(info.duration_s)},
        "slides": [_slide_entry(catalogue, recording_id, slide_id, slide_times, package_dir)
                   for slide_id, slide_times in times.items()],
        "speaker_only": [
            {"start": float(span.start_s), "end": float(span.end_s),
             "thumbnail": _copy(span.thumbnail, package_dir, f"thumbnails/{span.thumbnail.name}")
             if span.thumbnail else None}
            for span in spans if span.kind is ScreenKind.SPEAKER_ONLY],
        "sentences": [
            {"start": float(ls.sentence.start_s), "end": float(ls.sentence.end_s), "text": ls.sentence.text,
             "slide_id": ls.slide_id, "unsure": bool(ls.sentence.unsure), "speaker": ls.sentence.speaker}
            for ls in catalogue.sentences_for(recording_id)],
    }
    (package_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return read_report(package_dir, info.size_bytes)
