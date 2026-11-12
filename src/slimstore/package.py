"""Step 5 and the documents' last step: every processed file gets a package folder of the same shape.

每个包都是 <名字>.slim，里面有 manifest.json 和 slides/、thumbnails/、figures/ 三个文件夹；某种文件没有东西放进
某个文件夹时，这个文件夹留空，所以所有包的结构一样。录像的包是 level A 的小版本：文字、幻灯片和把它们连起来的
manifest。按页读取的文件（PDF、文档、图片）的包里，每一页指向原文件的那一页，带着这一页的文字；文档里嵌入的
图片复制到 figures/。
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from slimstore.catalogue import Catalogue
from slimstore.models import FigureRecord, ScreenKind
from slimstore.probe import MediaInfo

FOLDERS = ("slides", "thumbnails", "figures")  # 每个包都有这三个文件夹，没有内容时留空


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
    if slide.page_number is not None:  # 原文件留着，所以只记下是哪个文件的哪一页
        entry["page"] = {"path": str(catalogue.source_path(slide.origin_source_id)), "number": slide.page_number}
    elif slide.image_path is not None:
        # The picture travels with every package that shows it, even when an earlier recording showed it
        # first: clean-up may delete that recording.
        entry["image"] = _copy(slide.image_path, package_dir, f"slides/{slide_id}{slide.image_path.suffix}")
    entry["text"] = slide.text
    entry["spans"] = times
    return entry


def _figure_entry(figure: FigureRecord, package_dir: Path) -> dict:
    return {"page": figure.page_number, "image": _copy(figure.image_path, package_dir, f"figures/{figure.image_path.name}"),
            "width": figure.width, "height": figure.height, "bbox": list(figure.bbox)}


def _source(name: str, kind: str, size_bytes: int, sha256: str, *, duration_s: float | None,
            pages: int | None) -> dict:
    """manifest 里的 source：每种文件都有同样的键，录像没有页数，按页读取的文件没有时长。"""
    return {"name": name, "kind": kind, "size_bytes": size_bytes, "sha256": sha256, "duration_s": duration_s,
            "pages": pages}


def package_dir_for(source: Path, sha256: str, out_dir: Path) -> Path:
    """一个文件的包放在哪里：out_dir/<stem>.slim；这个名字已经是另一个文件的包时（两个不同文件夹里的
    talk.mp4，或者 Roadmap.pdf 和 Roadmap.pptx），放在 out_dir/<stem> <sha256 的前 8 位>.slim。"""
    plain = out_dir / f"{source.stem}.slim"
    if not plain.exists() or package_sha256(plain) == sha256:
        return plain
    return out_dir / f"{source.stem} {sha256[:8]}.slim"


def find_package(out_dir: Path, source: Path, sha256: str) -> Path | None:
    """这个文件已经建好的包，如果有的话。"""
    for folder in (out_dir / f"{source.stem}.slim", out_dir / f"{source.stem} {sha256[:8]}.slim"):
        if package_sha256(folder) == sha256:
            return folder
    return None


def package_sha256(package_dir: Path) -> str | None:
    """The sha256 of the file a package folder was built from, or None if it holds no readable package."""
    try:
        return json.loads((package_dir / "manifest.json").read_text(encoding="utf-8"))["source"]["sha256"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def read_report(package_dir: Path, before_bytes: int) -> PackageReport:
    """The report for a package that was built earlier."""
    return PackageReport(package_dir, before_bytes, _size_of(package_dir))


def _size_of(folder: Path) -> int:
    return sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())


def build_level_a(catalogue: Catalogue, recording_id: int, info: MediaInfo, out_dir: Path) -> PackageReport:
    """Write the recording's package: manifest.json, the slide pictures and the speaker thumbnails."""
    spans = catalogue.spans_for(recording_id)  # in time order
    times: dict[int, list[list[float]]] = {}  # slide id -> its spans, in order of first span
    for span in spans:
        if span.kind is ScreenKind.SLIDE and span.slide_id is not None:
            times.setdefault(span.slide_id, []).append([float(span.start_s), float(span.end_s)])

    def manifest(building: Path) -> dict:
        return {
            "level": "A",
            "source": _source(info.path.name, "recording", info.size_bytes, info.sha256,
                              duration_s=float(info.duration_s), pages=None),
            "slides": [_slide_entry(catalogue, slide_id, slide_times, building)
                       for slide_id, slide_times in times.items()],
            "figures": [],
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

    return _write(out_dir, package_dir_for(info.path, info.sha256, out_dir), info.size_bytes, manifest)


def build_document_package(catalogue: Catalogue, source_id: int, out_dir: Path) -> PackageReport:
    """写出按页读取的文件的包：每一页指向原文件的那一页，带着文字；嵌入图片复制到 figures/。没有时间、
    说话人和句子，所以 spans、speaker_only 和 sentences 都是空的。"""
    source = catalogue.source(source_id)
    slides = catalogue.slides_of_source(source_id)

    def manifest(building: Path) -> dict:
        return {
            "level": "A",
            "source": _source(source.path.name, source.kind, source.size_bytes, source.sha256, duration_s=None,
                              pages=len(slides)),
            "slides": [_slide_entry(catalogue, slide_id, [], building) for slide_id in slides],
            "figures": [_figure_entry(figure, building) for figure in catalogue.figures_of(source_id)],
            "speaker_only": [],
            "sentences": [],
        }

    return _write(out_dir, package_dir_for(source.path, source.sha256, out_dir), source.size_bytes, manifest)


def _write(out_dir: Path, package_dir: Path, before_bytes: int, manifest: Callable[[Path], dict]) -> PackageReport:
    """先在旁边一个隐藏文件夹里建好包，再换到位置上，所以中途停下不会留下半个包；package_dir_for 只给出
    装着同一个文件的包的文件夹，所以只会替换同一个文件的包。"""
    building = out_dir / f".{package_dir.name}.building"
    if building.exists():
        shutil.rmtree(building)
    building.mkdir(parents=True)
    for folder in FOLDERS:
        (building / folder).mkdir()
    (building / "manifest.json").write_text(json.dumps(manifest(building), ensure_ascii=False, indent=2),
                                            encoding="utf-8")
    if package_dir.exists():
        shutil.rmtree(package_dir)
    building.rename(package_dir)
    return read_report(package_dir, before_bytes)
