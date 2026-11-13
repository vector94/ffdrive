"""One recording from start to end: check, speech, slides, link, package.

This module only calls the step modules; the picture and sound logic lives in them.
Each finished step is recorded in the catalogue, so running again skips it. Each decision a step makes goes into
the processing log as a plain line with the numbers behind it; a run that resumes after a stop keeps its run id.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from functools import partial
from pathlib import Path

from ffdrive.area import SlideArea, find_slide_area
from ffdrive.core.catalogue import Catalogue
from ffdrive.search.pieces import rebuild_pieces
from ffdrive.processing.link import link, merge_adjacent
from ffdrive.processing.match import MatchResult, SlideCandidate, find_or_add_slide, iter_merge_builds
from ffdrive.core.models import ScreenKind, Sentence, SlideSpan
from ffdrive.processing.package import (PackageLevel, PackageReport, build_package, find_package, package_complete,
                             package_level, read_report)
from ffdrive.core.probe import MediaInfo, extract_audio, extract_subtitles, probe_media
from ffdrive.core.readable import clock, size
from ffdrive.storage.scan import document_details
from ffdrive.screen import classify, save_thumbnail
from ffdrive.stretches import MOTION_WARNING_SHARE, Stretch, find_stretches, iter_capture, motion_share, split_long
from ffdrive.engines import Engines, configured
from ffdrive.engines.ocr.interface import OcrEngine
from ffdrive.processing.words import UNREAD_FLAG
from ffdrive.transcribe import DEFAULT_MODEL, load_transcript, progress_path, read_progress, transcribe_isolated

Transcriber = Callable[[Path, str], list[Sentence]]
Progress = Callable[..., None]  # progress(step, fraction=None, detail="")
Log = Callable[..., None]  # log(step, event, message, data=None): one entry in the processing log
STEPS = ("speech", "slides", "package")  # the steps whose results are kept, so a run that stops can resume
LEVEL_RANK = {"A": 1, "B": 2, "C": 3}  # a level asked for is the least a package keeps: B keeps more than A
LOGGED_AS = {"speech": ["speech"], "slides": ["slides"], "package": ["link", "package"]}  # each step's log entries


def process_recording(recording: Path, *, catalogue: Catalogue, data_dir: Path, out_dir: Path,
                      model_name: str = DEFAULT_MODEL, force: bool = False,
                      transcriber: Transcriber = transcribe_isolated,
                      progress: Progress | None = None, level: PackageLevel = "A",
                      engines: Engines | None = None) -> PackageReport:
    """Make the smaller version of a recording: level A, or level B with the speech kept as sound. Raises
    UnreadableMediaError for a file we cannot read.

    The level is the least the package keeps. A recording processed before at a lower level only has its package
    built again; one already at that level or higher keeps its package, so adding a Level B recording again without
    asking for sound never takes its sound away. Only `force` builds it again from the start at the level asked for.

    `progress(step, fraction=None, detail="")` is told each step as it starts (check, speech, slides, link,
    package) and, for speech and slides, how far it has got: a fraction from 0 to 1 and a short text.
    """
    report = progress or (lambda step, fraction=None, detail="": None)
    engines = engines or configured()
    report("check")
    # Absolute paths everywhere: the same file reached another way is the same recording, the stored paths
    # work from any folder, and ffmpeg never reads a name such as "-intro.mp4" or "Sync: Q1.mp4" as an option.
    recording, data_dir, out_dir = Path(recording).resolve(), Path(data_dir).resolve(), Path(out_dir).resolve()
    info = probe_media(recording)
    known = catalogue.find_source_by_sha256(info.sha256)
    if known is not None:  # the same content under any name is never processed twice
        recording_id = known
        info = replace(info, path=catalogue.source_path(known))  # its package keeps the first name
    else:
        recording_id = catalogue.add_source("recording", recording, info.size_bytes, info.sha256,
                                            document_details(recording, "recording"))
    if force:
        catalogue.clear_recording_results(recording_id)
        catalogue.clear_steps(recording_id)
        catalogue.clear_log(recording_id)  # the log lives and dies with the results it explains
    done = [step for step in STEPS if catalogue.step_done(recording_id, step)]
    resumed = catalogue.last_run_id(recording_id) if done else None  # carry on the run that stopped
    if resumed is not None:  # a step that runs again tells its story again, once
        again = [logged for step in STEPS if step not in done for logged in LOGGED_AS[step]]
        catalogue.clear_log(recording_id, run_id=resumed, steps=again)
    log: Log = partial(catalogue.log, recording_id, resumed or uuid.uuid4().hex)
    if resumed is None and len(done) < len(STEPS):
        log("check", "file", _file_line(info), {"size_bytes": info.size_bytes, "duration_s": info.duration_s,
                                               "video": info.has_video, "audio": info.has_audio,
                                               "subtitle_streams": info.subtitle_streams})
    work = data_dir / "work" / str(recording_id)
    work.mkdir(parents=True, exist_ok=True)
    sentences_json = work / "sentences.json"

    if not catalogue.step_done(recording_id, "speech"):
        report("speech")
        sentences, source = _speech(recording, info, work, model_name, transcriber, report)
        sentences_json.write_text(json.dumps([asdict(s) for s in sentences], ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        log("speech", "transcript", _transcript_line(sentences, source),
            source | {"sentences": len(sentences),
                      "first_s": min((s.start_s for s in sentences), default=None),
                      "last_s": max((s.end_s for s in sentences), default=None)})
        catalogue.mark_step_done(recording_id, "speech")

    if not catalogue.step_done(recording_id, "slides"):
        report("slides")
        if info.has_video:
            _slides(recording, recording_id, catalogue, data_dir, work, report, log, info.duration_s, engines.ocr)
        catalogue.mark_step_done(recording_id, "slides")

    motion = catalogue.motion_warning(recording_id)
    if catalogue.step_done(recording_id, "package"):
        if not catalogue.pieces_of(recording_id):  # processed before pieces existed
            rebuild_pieces(catalogue, recording_id)
        found = find_package(out_dir, info.path, info.sha256)  # under its ending, or the older one
        built = package_level(found) if found is not None else None
        if built is not None and LEVEL_RANK.get(built, 0) >= LEVEL_RANK[level] and package_complete(found):
            return _remember(catalogue, recording_id, read_report(found, info.size_bytes), built, motion)
        if built is not None and LEVEL_RANK.get(built, 0) > LEVEL_RANK[level]:
            level = built  # made before content.md existed: built again at its own level, never a step down
        # a higher level, an older package, or another --out: build it again from the results kept, and log it again
        report("package")
        if resumed is not None:
            catalogue.clear_log(recording_id, run_id=resumed, steps=["package"])
        package = _package(catalogue, recording_id, info, out_dir, log, level, motion)
        return _remember(catalogue, recording_id, package, level, motion)
    report("link")
    sentences = [Sentence(**s) for s in json.loads(sentences_json.read_text(encoding="utf-8"))]
    linked = link(sentences, catalogue.spans_for(recording_id))
    catalogue.save_sentences(recording_id, linked)
    on_slide = sum(1 for ls in linked if ls.slide_id is not None)
    log("link", "linked", _link_line(on_slide, len(linked)),
        {"sentences": len(linked), "linked": on_slide, "unlinked": len(linked) - on_slide})
    rebuild_pieces(catalogue, recording_id)  # searchable by its words before the package is made
    report("package")
    package = _package(catalogue, recording_id, info, out_dir, log, level, motion)
    catalogue.mark_step_done(recording_id, "package")
    return _remember(catalogue, recording_id, package, level, motion)


def _package(catalogue: Catalogue, recording_id: int, info: MediaInfo, out_dir: Path, log: Log, level: PackageLevel,
             motion: bool) -> PackageReport:
    """Build the package at its level, and log its size before and after."""
    package = build_package(catalogue, recording_id, info, out_dir, level=level, motion_warning=motion)
    sound = ", with the speech kept as sound" if level == "B" and info.has_audio else ""
    log("package", "package", f"{size(package.before_bytes)} → {size(package.after_bytes)}, "
        f"{package.saved_share:.1%} saved{sound}",
        {"before_bytes": package.before_bytes, "after_bytes": package.after_bytes,
         "saved_share": package.saved_share, "package": package.package_dir.name, "level": level})
    return package


def _remember(catalogue: Catalogue, recording_id: int, report: PackageReport, level: str,
              motion: bool) -> PackageReport:
    """Record where the package is, how big, its level and whether it warns of motion; then hand the report back."""
    catalogue.set_package(recording_id, report.package_dir, report.after_bytes, level=level, motion_warning=motion)
    return report


def _speech(recording: Path, info: MediaInfo, work: Path, model_name: str, transcriber: Transcriber,
            report: Progress) -> tuple[list[Sentence], dict]:
    """Subtitles already in the file, then a .vtt or .srt next to it, and only then speech to text; with where the
    sentences came from, for the log."""
    if not info.has_audio:
        return [], {"source": "none"}
    if info.subtitle_streams:
        srt = extract_subtitles(recording, work / "subtitles.srt")
        if srt is not None:
            return load_transcript(srt), {"source": "subtitles"}
    for suffix in (".vtt", ".srt"):
        sidecar = recording.with_suffix(suffix)
        if sidecar.is_file():
            return load_transcript(sidecar), {"source": "sidecar", "file": sidecar.name}
    wav = extract_audio(recording, work / "sound.wav")
    report("speech", None, "loading the speech model")
    try:
        with _watch_speech(wav, info.duration_s, report):
            return transcriber(wav, model_name), {"source": "speech to text", "model": model_name}
    finally:
        wav.unlink(missing_ok=True)
        progress_path(wav).unlink(missing_ok=True)


@contextmanager
def _watch_speech(wav: Path, duration_s: float, report: Progress) -> Iterator[None]:
    """While speech to text runs in its own process, pass on how far it has got, once a second."""
    stop = threading.Event()

    def watch():
        while not stop.wait(1.0):
            done = read_progress(wav)
            if done is not None and duration_s > 0:
                report("speech", min(1.0, done / duration_s), f"{clock(done)} of {clock(duration_s)} transcribed")

    watcher = threading.Thread(target=watch, name="speech-progress", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        stop.set()
        watcher.join()
        done = read_progress(wav)  # the last word, so a short recording shows its progress too
        if done is not None and duration_s > 0:
            report("speech", min(1.0, done / duration_s), f"{clock(done)} of {clock(duration_s)} transcribed")


def _slides(recording: Path, recording_id: int, catalogue: Catalogue, data_dir: Path, work: Path,
            report: Progress, log: Log, duration_s: float, ocr: OcrEngine) -> None:
    """Find the stretches, sort each picture, match the slides and store the time spans.

    Pictures go through one at a time, so memory holds a few of them, however long the recording is.
    Progress: the slide area is the first 5%, finding where the slides change the next 55%, the pictures the rest.
    """
    report("slides", 0.0, "finding the slide area")
    area = find_slide_area(recording, progress=lambda f: report("slides", 0.05 * f, "finding the slide area"))
    log("slides", "area", _area_line(area), {"box": list(area.box), "how": area.how, "share": area.share})
    stretches = split_long(find_stretches(
        recording, area=area, stats_csv=work / "changes.csv",
        progress=lambda f: report("slides", 0.05 + 0.55 * f, "finding where the slides change")))
    log("slides", "stretches", f"{len(stretches)} stretches of unchanging picture", {"stretches": len(stretches)})
    moving = motion_share(work / "changes.csv", duration_s)
    if moving >= MOTION_WARNING_SHARE:  # a screen demo, a scrolling terminal or a turning model: no slide talk
        log("slides", "motion_warning", f"{moving:.0%} of the video shows continuous motion; static slides alone "
            "may miss screen activity", {"motion_share": round(moving, 3)})
    catalogue.set_motion_warning(recording_id, moving >= MOTION_WARNING_SHARE)
    spans: list[SlideSpan] = []

    def slide_candidates():
        for n, cap in enumerate(iter_capture(recording, stretches, area=area), start=1):
            report("slides", 0.6 + 0.4 * n / len(stretches), f"reading picture {n} of {len(stretches)}")
            kind, clean = classify(cap.image, ocr=ocr.read)
            if kind is ScreenKind.BLANK:
                log("slides", "blank", f"{_when(cap.stretch)} dropped as a blank screen", _times(cap.stretch))
                continue
            if kind is ScreenKind.SPEAKER_ONLY:
                thumb = data_dir / "thumbnails" / f"{recording_id}-{round(cap.stretch.start_s * 1000)}.webp"
                spans.append(SlideSpan(None, ScreenKind.SPEAKER_ONLY, cap.stretch.start_s, cap.stretch.end_s,
                                       thumbnail=save_thumbnail(clean, thumb)))
                log("slides", "speaker only", f"{_when(cap.stretch)} shows a speaker, not a slide: kept as a thumbnail",
                    _times(cap.stretch))
            else:
                yield SlideCandidate(cap.stretch, clean, ocr.read(clean))

    def joined(earlier: SlideCandidate, later: SlideCandidate) -> None:
        log("slides", "joined", f"{_when(earlier.stretch)} joined to the picture after it: a build step of one slide",
            _times(earlier.stretch) | {"next_start_s": later.stretch.start_s})

    for cand in iter_merge_builds(slide_candidates(), on_join=joined):
        found = find_or_add_slide(catalogue, recording_id, cand.image, cand.text, slides_dir=data_dir / "slides",
                                  ocr=ocr)
        log("slides", "matched", _match_line(cand, found),
            _times(cand.stretch) | {"slide_id": found.slide_id, "found": found.found, "reason": found.reason,
                                    "distance": found.distance, "similarity": found.similarity})
        if found.unread_share is not None and found.unread_share >= UNREAD_FLAG:
            log("slides", "partly read", f"{_when(cand.stretch)} slide {found.slide_id} {_title(cand.text)}: "
                f"{found.unread_share:.0%} of what is drawn on it is not in its text, such as a diagram, a picture "
                "or text too small to read", _times(cand.stretch) | {"slide_id": found.slide_id,
                                                                      "unread_share": found.unread_share})
        spans.append(SlideSpan(found.slide_id, ScreenKind.SLIDE, cand.stretch.start_s, cand.stretch.end_s))
    catalogue.save_spans(recording_id, merge_adjacent(sorted(spans, key=lambda sp: sp.start_s)))


# --- the processing log's lines ----------------------------------------------------------------

def _file_line(info: MediaInfo) -> str:
    streams = {(True, True): "picture and sound", (True, False): "picture, no sound",
               (False, True): "sound, no picture", (False, False): "no picture or sound"}[info.has_video, info.has_audio]
    tracks = info.subtitle_streams
    subtitles = f", {tracks} subtitle {'track' if tracks == 1 else 'tracks'}" if tracks else ""
    return f"{size(info.size_bytes)}, {clock(info.duration_s)} long, {streams}{subtitles}"


def _transcript_line(sentences: list[Sentence], source: dict) -> str:
    if source["source"] == "none":
        return "no sound, so no sentences"
    how = {"subtitles": "read from the file's subtitles", "speech to text": "by speech to text"}.get(
        source["source"], f"read from {source.get('file')}")
    if not sentences:
        return f"no sentences, {how}"
    first, last = min(s.start_s for s in sentences), max(s.end_s for s in sentences)
    count = f"{len(sentences)} {'sentence' if len(sentences) == 1 else 'sentences'}"
    return f"{count} from {clock(first)} to {clock(last)}, {how}"


def _area_line(area: SlideArea) -> str:
    x0, y0, x1, y1 = area.box
    where = f"slide area {x0}, {y0} to {x1}, {y1}"
    if area.how == "framed":
        return f"{where}: a framed rectangle holding {area.share:.0%} of the changes"
    if area.how == "groups":
        return f"{where}: around the changes, grown over the slide's background"
    return f"{where}: the whole picture, as almost nothing on it changes"


def _when(stretch: Stretch) -> str:
    start, end = clock(stretch.start_s), clock(stretch.end_s)
    # under a second shows as one time and how long, not "00:00–00:00"
    return f"{start}–{end}" if start != end else f"{start} ({stretch.end_s - stretch.start_s:.1f} s)"


def _times(stretch: Stretch) -> dict:
    return {"start_s": float(stretch.start_s), "end_s": float(stretch.end_s)}


def _match_line(cand: SlideCandidate, found: MatchResult) -> str:
    """Such as: 01:54–04:15 → slide 3 "Ethernet IEEE 802.3": seen before, words agree (fingerprint 2 apart, words 0.90)"""
    numbers = ([f"fingerprint {found.distance} apart"] if found.distance is not None else []) + (
        [f"words {found.similarity:.2f}"] if found.similarity is not None else [])
    title = _title(cand.text)
    if found.found:
        return f"{_when(cand.stretch)} → slide {found.slide_id} {title}: {found.reason} ({', '.join(numbers)})"
    nearest = f" (the nearest: {', '.join(numbers)})" if numbers else ""
    return f"{_when(cand.stretch)} → new slide {found.slide_id} {title}{nearest}"


def _title(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return f'"{lines[0][:40]}"' if lines else "with no words"


def _link_line(on_slide: int, sentences: int) -> str:
    line = f"{on_slide} of {sentences} {'sentence' if sentences == 1 else 'sentences'} linked to a slide"
    return line if on_slide == sentences else f"{line}; {sentences - on_slide} said while no slide showed"
