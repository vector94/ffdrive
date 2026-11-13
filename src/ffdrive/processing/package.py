"""Step 5: the smaller version of a recording, in a folder of its own, <name>.ffdrive; and the package of a document
or a picture, in the same shape.

Level A keeps what the recording said and showed: every sentence with its time, each slide with when it was on
screen (its picture, or a pointer to its PDF page or deck slide) and the speaker's pictures, all tied together in
manifest.json; content.md reads it in order, transcript.vtt plays it alongside, and chapters.vtt lets a player jump
from slide to slide. Level B adds the speech itself as
sound, audio.opus: one channel at 20 kbit/s, made for speech. The video is never kept.

manifest.json also says what the recording was made from: its name, path, size and date, and every place it is
stored in, with where each date came from.

Every package has the folders slides/, thumbnails/ and figures/, left empty when it has nothing for one, and its
manifest has the same keys, so all packages look alike. A document's or a picture's package has no times, speakers or
sentences: each page points to the file's page, with its text, and the pictures embedded in it are copied into
figures/. That file stays, as the package does not take its place.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.models import FigureRecord, FileRow, ScreenKind
from ffdrive.core.probe import MediaInfo
from ffdrive.core.readable import clock, size

PackageLevel = Literal["A", "B"]
SUFFIX = ".ffdrive"  # a package folder is the file's name with this ending, such as "Kick off.ffdrive"
OLDER_SUFFIX = ".slim"  # how package folders ended before the rename: still found and used, and moved when rebuilt
AUDIO = "audio.opus"
FOLDERS = ("slides", "thumbnails", "figures")  # every package has them, left empty when it has nothing for one
PAGE_KEYS = {"pdf": "pdf", "pptx": "deck", "document": "document", "image": "image"}  # a page's entry, by its file's kind
MIN_CUE_S = 0.5  # a sentence with no length still shows this long: WebVTT wants each cue to end after it starts
# One channel, 16 kHz, Opus at 20 kbit/s tuned for voice: about 9 MB an hour, and speech stays clear.
SPEECH_AS_OPUS = ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "20k", "-vbr", "on",
                  "-application", "voip"]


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
    origin = catalogue.source(slide.origin_source_id) if slide.page_number is not None else None
    if origin is not None:  # a page of a PDF, a document or a picture, or a deck's slide
        entry[PAGE_KEYS[origin.kind]] = {"path": str(origin.path), "page": slide.page_number}
    if slide.image_path is not None and (origin is None or origin.kind == "pptx"):
        # The picture travels with every package that shows it, even when an earlier recording or a deck showed it
        # first: clean-up may delete that file. Other pages are drawn from their file, which is kept.
        entry["image"] = _copy(slide.image_path, package_dir, f"slides/{slide_id}{slide.image_path.suffix}")
    entry["text"] = slide.text  # the plain reading, which matching compares
    if slide.read_text is not None:
        entry["read_text"] = slide.read_text  # the closer reading of a slide first seen in a recording, as shown
    entry["notes"] = slide.notes
    entry["spans"] = times
    return entry


def package_dir_for(info: MediaInfo, out_dir: Path) -> Path:
    """Where a recording's package goes: see package_folder."""
    return package_folder(out_dir, info.path, info.sha256)


def package_folder(out_dir: Path, path: Path, sha256: str) -> Path:
    """Where a file's package goes: out_dir/<stem>.ffdrive, or out_dir/<stem> <first 8 of its sha256>.ffdrive
    when that name already holds another file's package (two talk.mp4 files in different folders, or talk.mp4 and
    talk.pdf)."""
    plain, named = _folders(out_dir, path, sha256, SUFFIX)
    if not plain.exists() or package_sha256(plain) == sha256:
        return plain
    return named


def find_package(out_dir: Path, recording: Path, sha256: str) -> Path | None:
    """The package folder already built for this file, if there is one: under its ending, else the older ending."""
    for suffix in (SUFFIX, OLDER_SUFFIX):
        for folder in _folders(out_dir, recording, sha256, suffix):
            if package_sha256(folder) == sha256:
                return folder
    return None


def _folders(out_dir: Path, path: Path, sha256: str, suffix: str) -> tuple[Path, Path]:
    """The two names a file's package folder can have with this ending: plain, and with the start of its sha256."""
    return out_dir / f"{path.stem}{suffix}", out_dir / f"{path.stem} {sha256[:8]}{suffix}"


def package_sha256(package_dir: Path) -> str | None:
    """The sha256 of the file a package folder was built from, or None if it holds no readable package."""
    try:
        return json.loads((package_dir / "manifest.json").read_text(encoding="utf-8"))["source"]["sha256"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def package_complete(package_dir: Path) -> bool:
    """Whether a package folder holds every file a package has now; one made before content.md and transcript.vtt
    existed does not."""
    return all((package_dir / name).is_file()
               for name in ("manifest.json", "content.md", "transcript.vtt", "chapters.vtt"))


def package_level(package_dir: Path) -> str | None:
    """The level a package folder was built at, or None if it holds no readable package."""
    try:
        return json.loads((package_dir / "manifest.json").read_text(encoding="utf-8"))["level"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def read_report(package_dir: Path, before_bytes: int) -> PackageReport:
    """The report for a package that was built earlier."""
    return PackageReport(package_dir, before_bytes, size_of(package_dir))


def size_of(folder: Path) -> int:
    """What the files in a folder and its subfolders take."""
    return sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())


def build_level_a(catalogue: Catalogue, recording_id: int, info: MediaInfo, out_dir: Path) -> PackageReport:
    """The level A package: see build_package."""
    return build_package(catalogue, recording_id, info, out_dir, level="A")


def build_package(catalogue: Catalogue, recording_id: int, info: MediaInfo, out_dir: Path, *,
                  level: PackageLevel = "A", motion_warning: bool = False) -> PackageReport:
    """Write the package folder: manifest.json, content.md, transcript.vtt, the slide pictures, the speaker's
    pictures, and at level B the speech as audio.opus, when the recording has sound.

    It is built in a hidden folder next to it and then put in place, so a stopped run leaves no half
    package, and only a package of this same recording is ever replaced.
    """
    from ffdrive.storage.inventory import Inventory
    from ffdrive.processing.library import recording_document  # it reads the recording in order, as the viewer shows it

    package_dir = package_dir_for(info, out_dir)
    building = _start(out_dir, package_dir)

    spans = catalogue.spans_for(recording_id)  # in time order
    times: dict[int, list[list[float]]] = {}  # slide id -> its spans, in order of first span
    for span in spans:
        if span.kind is ScreenKind.SLIDE and span.slide_id is not None:
            times.setdefault(span.slide_id, []).append([float(span.start_s), float(span.end_s)])

    manifest = {
        "level": level,
        "motion_warning": motion_warning,
        "source": {"name": info.path.name, "path": str(info.path), "kind": "recording", "size_bytes": info.size_bytes,
                   "sha256": info.sha256, "duration_s": float(info.duration_s), "pages": None,
                   "modified_at": _modified(info.path)},
        "origins": [_origin(row) for row in Inventory(catalogue).copies_of(recording_id)],
        "slides": [_slide_entry(catalogue, slide_id, slide_times, building) for slide_id, slide_times in times.items()],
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
    try:
        if level == "B" and info.has_audio:
            _speech_as_sound(info.path, building / AUDIO, timeout_s=max(600.0, float(info.duration_s)))
            manifest["audio"] = AUDIO
        sections = recording_document(catalogue, recording_id)["sections"]
        (building / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        (building / "content.md").write_text(_content_md(info, manifest, sections), encoding="utf-8")
        (building / "transcript.vtt").write_text(_transcript_vtt(sections), encoding="utf-8")
        (building / "chapters.vtt").write_text(_chapters_vtt(sections), encoding="utf-8")
    except BaseException:
        shutil.rmtree(building, ignore_errors=True)  # no half package left behind
        raise
    _finish(building, package_dir, out_dir, info.path, info.sha256)
    return read_report(package_dir, info.size_bytes)


def build_document_package(catalogue: Catalogue, source_id: int, out_dir: Path) -> PackageReport:
    """Write the package of a document or a picture: manifest.json, with each page pointing to the file's page and
    holding its text, and the pictures embedded in it, copied into figures/. Built and put in place as a recording's
    package is."""
    from ffdrive.storage.inventory import Inventory

    source = catalogue.source(source_id)
    package_dir = package_folder(out_dir, source.path, source.sha256)
    building = _start(out_dir, package_dir)
    slides = catalogue.slides_of_source(source_id)
    manifest = {
        "level": None,  # levels are for the smaller versions of recordings; this package only points to the pages
        "motion_warning": False,
        "source": {"name": source.path.name, "path": str(source.path), "kind": source.kind,
                   "size_bytes": source.size_bytes, "sha256": source.sha256, "duration_s": None, "pages": len(slides),
                   "modified_at": _modified(source.path)},
        "origins": [_origin(row) for row in Inventory(catalogue).copies_of(source_id)],
        "slides": [_slide_entry(catalogue, slide_id, [], building) for slide_id in slides],
        "figures": [_figure_entry(figure, building) for figure in catalogue.figures_of(source_id)],
        "speaker_only": [],
        "sentences": [],
    }
    try:
        (building / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    except BaseException:
        shutil.rmtree(building, ignore_errors=True)  # no half package left behind
        raise
    _finish(building, package_dir, out_dir, source.path, source.sha256)
    return read_report(package_dir, source.size_bytes)


def _figure_entry(figure: FigureRecord, package_dir: Path) -> dict:
    """A picture embedded in a page: its copy in the package, its size in pixels and where it sits on the page."""
    return {"page": figure.page_number, "image": _copy(figure.image_path, package_dir, f"figures/{figure.image_path.name}"),
            "width": figure.width, "height": figure.height, "bbox": list(figure.bbox)}


def _start(out_dir: Path, package_dir: Path) -> Path:
    """An empty hidden folder next to the package to build it in, with the folders every package has. A stopped run
    leaves no half package: the package is only put in place once it is whole."""
    building = out_dir / f".{package_dir.name}.building"
    if building.exists():
        shutil.rmtree(building)
    building.mkdir(parents=True)
    for folder in FOLDERS:
        (building / folder).mkdir()
    return building


def _finish(building: Path, package_dir: Path, out_dir: Path, path: Path, sha256: str) -> None:
    """Put the package built in `building` in place, and remove one of the same file under the older ending: never
    two packages of one file. package_folder only gives a folder that holds this same file's package, so no other
    file's package is ever replaced."""
    if package_dir.exists():
        shutil.rmtree(package_dir)
    building.rename(package_dir)
    for older in _folders(out_dir, path, sha256, OLDER_SUFFIX):
        if package_sha256(older) == sha256:
            shutil.rmtree(older)


def _speech_as_sound(recording: Path, dest: Path, *, timeout_s: float) -> None:
    """Keep the main sound track as Opus, made for speech. Raises CalledProcessError when ffmpeg cannot, and
    TimeoutExpired when it takes longer than `timeout_s` (ffmpeg does it many times faster than the recording lasts,
    so that means it is stuck)."""
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-i", str(recording), "-map", "0:a:0",
                    *SPEECH_AS_OPUS, str(dest)], check=True, capture_output=True, timeout=timeout_s)


def _modified(path: Path) -> str | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat()
    except OSError:  # moved or deleted since it was read
        return None


def _origin(row: FileRow) -> dict:
    """Where a copy of the recording is stored, with its dates and where they came from."""
    def iso(moment: datetime | None) -> str | None:
        return moment.isoformat() if moment else None

    return {"place_name": row.place_name, "path": str(row.path), "owner": row.owner, "doc_number": row.doc_number,
            "revision": row.revision, "doc_date": iso(row.doc_date), "date_source": row.date_source,
            "modified_at": iso(row.modified_at)}


# --- content.md: the recording to read, in order ----------------------------------------------------------------------

def _content_md(info: MediaInfo, manifest: dict, sections: list[dict]) -> str:
    level, audio = manifest["level"], manifest.get("audio")
    lines = [f"# {info.path.name}", "", f"- Length: {clock(info.duration_s)}",
             f"- Original: {info.path} ({size(info.size_bytes)})"
             + (f", last changed {manifest['source']['modified_at'][:10]}" if manifest["source"]["modified_at"] else "")]
    lines += [f"- Stored in {origin['place_name']}: {origin['path']}" for origin in manifest["origins"]]
    kept = ["every sentence said", "each slide with when it was on screen", "the speaker's pictures"]
    kept += [f"the speech as sound in {audio}"] if audio else []
    lines.append(f"- This smaller version (level {level}) keeps {', '.join(kept[:-1])}, and {kept[-1]}. "
                 + ("The video is not kept." if audio else "The video and its sound are not kept."))
    if manifest["motion_warning"]:
        lines.append("- Warning: much of the video shows continuous motion, such as a screen demo; the slides kept "
                     "may miss what moved.")
    for section in sections:
        lines += ["", f"## [{clock(section['start'])}–{clock(section['end'])}] {_title(section)}", ""]
        slide = section["slide"]
        if slide is not None:
            source = slide["source"]
            lines.append(f"*From {source['pdf']}, {'slide' if source['kind'] == 'pptx' else 'page'} {source['page']}.*"
                         if "pdf" in source else "*A picture taken from the recording.*")
            text = [line.strip() for line in slide["text"].splitlines() if line.strip()]
            if text:
                lines += [""] + "\n>\n".join(f"> {_plain(line)}" for line in text).split("\n")
            if slide["notes"].strip():
                lines += ["", f"**Speaker notes:** {' '.join(slide['notes'].split())}"]
        elif section["kind"] == "speaker_only":
            lines.append("*The speaker, with no slide.*")
        else:
            lines.append("*No slide on screen.*")
        if section["sentences"]:
            lines.append("")
            for said in section["sentences"]:
                who = f"{said['speaker']}: " if said["speaker"] else ""
                lines.append(f"- {clock(said['start'])} {who}{'[unsure] ' if said['unsure'] else ''}"
                             f"{' '.join(said['text'].split())}")
    return "\n".join(lines) + "\n"


def _title(section: dict) -> str:
    """A section's heading: the first line of its slide's text, or what was on screen."""
    if section["slide"] is not None:
        first = next((line.strip() for line in section["slide"]["text"].splitlines() if line.strip()), "")
        return first.lstrip("#").strip() or "Slide"
    return "Speaker only" if section["kind"] == "speaker_only" else "No slide"


def _plain(line: str) -> str:
    """A line of slide text that Markdown shows as written, not as a heading."""
    return "\\" + line if line.startswith("#") else line


# --- transcript.vtt: the words with their times, for any player ------------------------------------------------------

def _transcript_vtt(sections: list[dict]) -> str:
    """WebVTT: a NOTE where each slide or speaker shot begins, and a cue for each sentence, in time order."""
    events: list[tuple[float, int, str]] = []
    for section in sections:
        if section["kind"] != "none":
            what = "Slide" if section["kind"] == "slide" else "Speaker only"
            events.append((section["start"], 0, f"NOTE {what} at {_vtt_time(section['start'])}: "
                                                f"{_cue_text(_title(section))}"))
        for said in section["sentences"]:
            voice = f"<v {_cue_text(said['speaker'])}>" if said["speaker"] else ""
            end = max(said["end"], said["start"] + MIN_CUE_S)
            events.append((said["start"], 1, f"{_vtt_time(said['start'])} --> {_vtt_time(end)}"
                                             f"\n{voice}{_cue_text(said['text'])}"))
    return "WEBVTT\n\n" + "".join(block + "\n\n" for _, _, block in sorted(events, key=lambda e: (e[0], e[1])))


def _chapters_vtt(sections: list[dict]) -> str:
    """WebVTT chapters: one for each slide or speaker shot on screen, named by it, for players that jump between
    chapters. The stretches with nothing on screen are left out."""
    cues = [f"{_vtt_time(section['start'])} --> {_vtt_time(max(section['end'], section['start'] + MIN_CUE_S))}\n"
            f"{_cue_text(_title(section))}" for section in sections if section["kind"] != "none"]
    return "WEBVTT\n\n" + "".join(cue + "\n\n" for cue in cues)


def _vtt_time(seconds: float) -> str:
    ms = max(0, round(seconds * 1000))
    hours, ms = divmod(ms, 3_600_000)
    minutes, ms = divmod(ms, 60_000)
    return f"{hours:02d}:{minutes:02d}:{ms // 1000:02d}.{ms % 1000:03d}"


def _cue_text(text: str) -> str:
    """Text a cue or a note may hold: on one line, with no arrow, and with WebVTT's own marks written as text."""
    flat = " ".join(text.replace("-->", "→").split())
    return flat.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
