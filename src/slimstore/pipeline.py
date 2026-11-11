"""One recording from start to end: check, speech, slides, link, package.

This module only calls the step modules; the picture and sound logic lives in them.
Each finished step is recorded in the catalogue, so running again skips it.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path

from slimstore.area import find_slide_area
from slimstore.catalogue import Catalogue
from slimstore.link import link, merge_adjacent
from slimstore.match import SlideCandidate, find_or_add_slide, iter_merge_builds
from slimstore.models import ScreenKind, Sentence, SlideSpan
from slimstore.package import PackageReport, build_level_a, package_dir_for, package_sha256, read_report
from slimstore.probe import MediaInfo, extract_audio, extract_subtitles, probe_media
from slimstore.screen import classify, save_thumbnail
from slimstore.stretches import find_stretches, iter_capture, split_long
from slimstore.text import ocr_text
from slimstore.transcribe import DEFAULT_MODEL, load_transcript, progress_path, read_progress, transcribe_isolated

Transcriber = Callable[[Path, str], list[Sentence]]
Progress = Callable[..., None]  # progress(step, fraction=None, detail="")


def process_recording(recording: Path, *, catalogue: Catalogue, data_dir: Path, out_dir: Path,
                      model_name: str = DEFAULT_MODEL, force: bool = False,
                      transcriber: Transcriber = transcribe_isolated,
                      progress: Progress | None = None) -> PackageReport:
    """Make the level A smaller version of a recording. Raises UnreadableMediaError for a file we cannot read.

    `progress(step, fraction=None, detail="")` is told each step as it starts (check, speech, slides, link,
    package) and, for speech and slides, how far it has got: a fraction from 0 to 1 and a short text.
    """
    report = progress or (lambda step, fraction=None, detail="": None)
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
        recording_id = catalogue.add_source("recording", recording, info.size_bytes, info.sha256)
    if force:
        catalogue.clear_recording_results(recording_id)
        catalogue.clear_steps(recording_id)
    work = data_dir / "work" / str(recording_id)
    work.mkdir(parents=True, exist_ok=True)
    sentences_json = work / "sentences.json"

    if not catalogue.step_done(recording_id, "speech"):
        report("speech")
        sentences = _speech(recording, info, work, model_name, transcriber, report)
        sentences_json.write_text(json.dumps([asdict(s) for s in sentences], ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        catalogue.mark_step_done(recording_id, "speech")

    if not catalogue.step_done(recording_id, "slides"):
        report("slides")
        if info.has_video:
            _slides(recording, recording_id, catalogue, data_dir, work, report)
        catalogue.mark_step_done(recording_id, "slides")

    if catalogue.step_done(recording_id, "package"):
        package_dir = package_dir_for(info, out_dir)
        if package_sha256(package_dir) == info.sha256:
            return _remember(catalogue, recording_id, read_report(package_dir, info.size_bytes))
        # e.g. another --out: build it there
        return _remember(catalogue, recording_id, build_level_a(catalogue, recording_id, info, out_dir))
    report("link")
    sentences = [Sentence(**s) for s in json.loads(sentences_json.read_text(encoding="utf-8"))]
    catalogue.save_sentences(recording_id, link(sentences, catalogue.spans_for(recording_id)))
    report("package")
    package = build_level_a(catalogue, recording_id, info, out_dir)
    catalogue.mark_step_done(recording_id, "package")
    return _remember(catalogue, recording_id, package)


def _remember(catalogue: Catalogue, recording_id: int, report: PackageReport) -> PackageReport:
    """Record where the package is and how big, then hand the report back."""
    catalogue.set_package(recording_id, report.package_dir, report.after_bytes)
    return report


def _speech(recording: Path, info: MediaInfo, work: Path, model_name: str, transcriber: Transcriber,
            report: Progress) -> list[Sentence]:
    """Subtitles already in the file, then a .vtt or .srt next to it, and only then speech to text."""
    if not info.has_audio:
        return []
    if info.subtitle_streams:
        srt = extract_subtitles(recording, work / "subtitles.srt")
        if srt is not None:
            return load_transcript(srt)
    for suffix in (".vtt", ".srt"):
        sidecar = recording.with_suffix(suffix)
        if sidecar.is_file():
            return load_transcript(sidecar)
    wav = extract_audio(recording, work / "sound.wav")
    report("speech", None, "loading the speech model")
    try:
        with _watch_speech(wav, info.duration_s, report):
            return transcriber(wav, model_name)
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
                report("speech", min(1.0, done / duration_s), f"{_clock(done)} of {_clock(duration_s)} transcribed")

    watcher = threading.Thread(target=watch, name="speech-progress", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        stop.set()
        watcher.join()
        done = read_progress(wav)  # the last word, so a short recording shows its progress too
        if done is not None and duration_s > 0:
            report("speech", min(1.0, done / duration_s), f"{_clock(done)} of {_clock(duration_s)} transcribed")


def _clock(seconds: float) -> str:
    s = int(seconds)
    h, m = divmod(s // 60, 60)
    return f"{h}:{m:02d}:{s % 60:02d}" if h else f"{m:02d}:{s % 60:02d}"


def _slides(recording: Path, recording_id: int, catalogue: Catalogue, data_dir: Path, work: Path,
            report: Progress) -> None:
    """Find the stretches, sort each picture, match the slides and store the time spans.

    Pictures go through one at a time, so memory holds a few of them, however long the recording is.
    Progress: the slide area is the first 5%, finding where the slides change the next 55%, the pictures the rest.
    """
    report("slides", 0.0, "finding the slide area")
    area = find_slide_area(recording, progress=lambda f: report("slides", 0.05 * f, "finding the slide area"))
    stretches = split_long(find_stretches(
        recording, area=area, stats_csv=work / "changes.csv",
        progress=lambda f: report("slides", 0.05 + 0.55 * f, "finding where the slides change")))
    spans: list[SlideSpan] = []

    def slide_candidates():
        for n, cap in enumerate(iter_capture(recording, stretches, area=area), start=1):
            report("slides", 0.6 + 0.4 * n / len(stretches), f"reading picture {n} of {len(stretches)}")
            kind, clean = classify(cap.image)
            if kind is ScreenKind.BLANK:
                continue
            if kind is ScreenKind.SPEAKER_ONLY:
                thumb = data_dir / "thumbnails" / f"{recording_id}-{round(cap.stretch.start_s * 1000)}.webp"
                spans.append(SlideSpan(None, ScreenKind.SPEAKER_ONLY, cap.stretch.start_s, cap.stretch.end_s,
                                       thumbnail=save_thumbnail(clean, thumb)))
            else:
                yield SlideCandidate(cap.stretch, clean, ocr_text(clean))

    for cand in iter_merge_builds(slide_candidates()):
        found = find_or_add_slide(catalogue, recording_id, cand.image, cand.text, slides_dir=data_dir / "slides")
        spans.append(SlideSpan(found.slide_id, ScreenKind.SLIDE, cand.stretch.start_s, cand.stretch.end_s))
    catalogue.save_spans(recording_id, merge_adjacent(sorted(spans, key=lambda sp: sp.start_s)))
