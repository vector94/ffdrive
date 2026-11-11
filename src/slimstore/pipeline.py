"""One recording from start to end: check, speech, slides, link, package.

This module only calls the step modules; the picture and sound logic lives in them.
Each finished step is recorded in the catalogue, so running again skips it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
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
from slimstore.transcribe import DEFAULT_MODEL, load_transcript, transcribe_isolated

Transcriber = Callable[[Path, str], list[Sentence]]


def process_recording(recording: Path, *, catalogue: Catalogue, data_dir: Path, out_dir: Path,
                      model_name: str = DEFAULT_MODEL, force: bool = False,
                      transcriber: Transcriber = transcribe_isolated,
                      progress: Callable[[str], None] | None = None) -> PackageReport:
    """Make the level A smaller version of a recording. Raises UnreadableMediaError for a file we cannot read.

    `progress` is told the name of each step as it starts: check, speech, slides, link, package.
    """
    report = progress or (lambda step: None)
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
        sentences = _speech(recording, info, work, model_name, transcriber)
        sentences_json.write_text(json.dumps([asdict(s) for s in sentences], ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        catalogue.mark_step_done(recording_id, "speech")

    if not catalogue.step_done(recording_id, "slides"):
        report("slides")
        if info.has_video:
            _slides(recording, recording_id, catalogue, data_dir, work)
        catalogue.mark_step_done(recording_id, "slides")

    if catalogue.step_done(recording_id, "package"):
        package_dir = package_dir_for(info, out_dir)
        if package_sha256(package_dir) == info.sha256:
            return read_report(package_dir, info.size_bytes)
        return build_level_a(catalogue, recording_id, info, out_dir)  # e.g. another --out: build it there
    report("link")
    sentences = [Sentence(**s) for s in json.loads(sentences_json.read_text(encoding="utf-8"))]
    catalogue.save_sentences(recording_id, link(sentences, catalogue.spans_for(recording_id)))
    report("package")
    package = build_level_a(catalogue, recording_id, info, out_dir)
    catalogue.mark_step_done(recording_id, "package")
    return package


def _speech(recording: Path, info: MediaInfo, work: Path, model_name: str,
            transcriber: Transcriber) -> list[Sentence]:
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
    try:
        return transcriber(wav, model_name)
    finally:
        wav.unlink(missing_ok=True)


def _slides(recording: Path, recording_id: int, catalogue: Catalogue, data_dir: Path, work: Path) -> None:
    """Find the stretches, sort each picture, match the slides and store the time spans.

    Pictures go through one at a time, so memory holds a few of them, however long the recording is.
    """
    area = find_slide_area(recording)
    stretches = split_long(find_stretches(recording, area=area, stats_csv=work / "changes.csv"))
    spans: list[SlideSpan] = []

    def slide_candidates():
        for cap in iter_capture(recording, stretches, area=area):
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
