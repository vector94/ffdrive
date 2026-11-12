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


def _slide_entry(catalogue: Catalogue, slide_id: int, times: list[list[float]], package_dir: Path) -> dict:
    slide = catalogue.get_slide(slide_id)
    entry: dict = {"slide_id": slide_id}
    if slide.page_number is not None:
        entry["pdf"] = {"path": str(catalogue.source_path(slide.origin_source_id)), "page": slide.page_number}
    elif slide.image_path is not None:
        # The picture travels with every package that shows it, even when an earlier recording showed it
        # first: clean-up may delete that recording.
        entry["image"] = _copy(slide.image_path, package_dir, f"slides/{slide_id}{slide.image_path.suffix}")
    entry["text"] = slide.text
    entry["spans"] = times
    return entry


def package_dir_for(info: MediaInfo, out_dir: Path) -> Path:
    """Where a recording's package goes: see package_folder."""
    return package_folder(out_dir, info.path, info.sha256)


def package_folder(out_dir: Path, path: Path, sha256: str) -> Path:
    """Where a file's package goes: out_dir/<stem>.slim, or out_dir/<stem> <first 8 of its sha256>.slim
    when that name already holds another file's package (two talk.mp4 files in different folders, or talk.mp4 and
    talk.pdf)."""
    plain = out_dir / f"{path.stem}.slim"
    if not plain.exists() or package_sha256(plain) == sha256:
        return plain
    return out_dir / f"{path.stem} {sha256[:8]}.slim"


def find_package(out_dir: Path, recording: Path, sha256: str) -> Path | None:
    """The package folder already built for this file, if there is one."""
    for folder in (out_dir / f"{recording.stem}.slim", out_dir / f"{recording.stem} {sha256[:8]}.slim"):
        if package_sha256(folder) == sha256:
            return folder
    return None


def package_sha256(package_dir: Path) -> str | None:
    """The sha256 of the recording a package folder was built from, or None if it holds no readable package."""
    try:
        return json.loads((package_dir / "manifest.json").read_text(encoding="utf-8"))["source"]["sha256"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def read_report(package_dir: Path, before_bytes: int) -> PackageReport:
    """The report for a package that was built earlier."""
    return PackageReport(package_dir, before_bytes, size_of(package_dir))


def size_of(folder: Path) -> int:
    """What the files in a folder and its subfolders take."""
    return sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())


def build_level_a(catalogue: Catalogue, recording_id: int, info: MediaInfo, out_dir: Path) -> PackageReport:
    """Write the package folder with manifest.json, the slide pictures and the speaker thumbnails.

    It is built in a hidden folder next to it and then put in place, so a stopped run leaves no half
    package, and only a package of this same recording is ever replaced.
    """
    package_dir = package_dir_for(info, out_dir)
    building = out_dir / f".{package_dir.name}.building"
    if building.exists():
        shutil.rmtree(building)
    building.mkdir(parents=True)

    spans = catalogue.spans_for(recording_id)  # in time order
    times: dict[int, list[list[float]]] = {}  # slide id -> its spans, in order of first span
    for span in spans:
        if span.kind is ScreenKind.SLIDE and span.slide_id is not None:
            times.setdefault(span.slide_id, []).append([float(span.start_s), float(span.end_s)])

    manifest = {
        "level": "A",
        "source": {"name": info.path.name, "size_bytes": info.size_bytes, "sha256": info.sha256,
                   "duration_s": float(info.duration_s)},
        "slides": [_slide_entry(catalogue, slide_id, slide_times, building) for slide_id, slide_times in times.items()],
        "speaker_only": [
            {"start": float(span.start_s), "end": float(span.end_s),
             "thumbnail": _copy(span.thumbnail, building, f"thumbnails/{span.thumbnail.name}")
             if span.thumbnail else None}
            for span in spans if span.kind is ScreenKind.SPEAKER_ONLY],
        "sentences": [
            {"start": float(ls.sentence.start_s), "end": float(ls.sentence.end_s), "text": ls.sentence.text,
             "slide_id": ls.slide_id, "unsure": bool(ls.sentence.unsure), "speaker": ls.sentence.speaker}
            for ls in catalogue.sentences_for(recording_id)],
    }
    (building / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    if package_dir.exists():  # package_dir_for only gives a folder that holds this recording's package
        shutil.rmtree(package_dir)
    building.rename(package_dir)
    return read_report(package_dir, info.size_bytes)
