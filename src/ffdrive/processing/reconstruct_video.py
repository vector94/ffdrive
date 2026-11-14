"""Reconstruct a playable MP4 video from a compacted recording package or from pure text + timing metadata alone.

Supports three automatic recovery tiers when original or compacted media files are absent:
1. `package` (Level B): original/matched slide images + original Opus speech (`audio.opus`) + embedded subtitles.
2. `hybrid` (Level A): original/matched slide images + offline time-aligned TTS speech (or silence) + subtitles.
3. `metadata_only`: rendered 1280x720 vector slide/transcript cards from text + offline TTS speech + subtitles,
   marked with an explicit "Reconstructed from metadata" badge so viewers know the visuals were synthesized.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
import pymupdf
from PIL import Image

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.models import ScreenKind
from ffdrive.core.readable import clock
from ffdrive.processing.library import slide_picture
from ffdrive.processing.package import AUDIO, PAGE_KEYS, find_package

FRAME_W = 1280
FRAME_H = 720
AUDIO_HZ = 16_000
VIDEO_FPS = 2

ReconstructMode = Literal["package", "hybrid", "metadata_only"]
VisualSource = Literal["slides", "mixed", "metadata_cards"]
AudioSource = Literal["original_opus", "synthesized_tts", "silent"]


class VideoReconstructError(Exception):
    """Raised when a recording video cannot be reconstructed from the given catalogue item or manifest."""


@dataclass(frozen=True)
class ReconstructedVideoReport:
    output_path: Path
    duration_s: float
    size_bytes: int
    mode: ReconstructMode
    visual_source: VisualSource
    audio_source: AudioSource
    sections: int
    sentences: int


@dataclass(frozen=True)
class _Utterance:
    start_s: float
    end_s: float
    text: str
    speaker: str | None = None


@dataclass(frozen=True)
class _VisualSpan:
    start_s: float
    end_s: float
    kind: Literal["slide", "speaker", "discussion"]
    label: str
    text: str
    notes: str = ""
    image_path: Path | None = None
    pdf_page: tuple[Path, int] | None = None


@dataclass(frozen=True)
class _VideoPlan:
    title: str
    duration_s: float
    spans: list[_VisualSpan]
    utterances: list[_Utterance]
    audio_path: Path | None
    force_metadata: bool


def reconstruct_recording_video(
    catalogue: Catalogue,
    recording_id: int,
    target: Path,
    *,
    data_dir: Path,
    out_dir: Path,
    metadata_only: bool = False,
) -> ReconstructedVideoReport:
    """Reconstruct an MP4 video for `recording_id` in the catalogue, falling back gracefully to pure metadata."""
    try:
        src = catalogue.source(recording_id)
    except KeyError:
        raise VideoReconstructError(f"recording {recording_id} is not in the catalogue") from None
    if src.kind != "recording":
        raise VideoReconstructError(f"{src.path.name} is a {src.kind}, not a recording")

    data_dir, out_dir, target = Path(data_dir).resolve(), Path(out_dir).resolve(), Path(target).resolve()
    package = None if metadata_only else find_package(out_dir, src.path, src.sha256)
    manifest = _read_manifest(package / "manifest.json") if package is not None else None

    duration_s = _catalogue_duration(catalogue, recording_id, manifest)
    audio_path: Path | None = None
    if not metadata_only and package is not None:
        audio_name = manifest.get("audio") if manifest else AUDIO
        if audio_name and (package / audio_name).is_file():
            audio_path = package / audio_name

    pkg_slide_images: dict[int, Path] = {}
    if not metadata_only and package is not None and manifest is not None:
        for entry in manifest.get("slides", ()):
            sid = entry.get("slide_id")
            rel = entry.get("image")
            if isinstance(sid, int) and isinstance(rel, str) and (package / rel).is_file():
                pkg_slide_images[sid] = package / rel

    utterances = [
        _Utterance(
            start_s=max(0.0, float(ls.sentence.start_s)),
            end_s=max(float(ls.sentence.start_s), float(ls.sentence.end_s)),
            text=ls.sentence.text.strip(),
            speaker=ls.sentence.speaker,
        )
        for ls in catalogue.sentences_for(recording_id)
        if ls.sentence.text and ls.sentence.text.strip()
    ]

    raw_spans: list[_VisualSpan] = []
    slide_numbers: dict[int, int] = {}
    for span in catalogue.spans_for(recording_id):
        if span.end_s <= span.start_s:
            continue
        if span.kind is ScreenKind.SLIDE and span.slide_id is not None:
            slide = catalogue.get_slide(span.slide_id)
            num = slide_numbers.setdefault(span.slide_id, len(slide_numbers) + 1)
            label = f"Page {slide.page_number}" if slide.page_number is not None else f"Slide {num}"
            img: Path | None = None
            if not metadata_only:
                img = _safe_slide_picture(catalogue, span.slide_id, data_dir) or pkg_slide_images.get(span.slide_id)
            text = (slide.read_text if slide.read_text is not None else slide.text) or ""
            raw_spans.append(
                _VisualSpan(
                    start_s=float(span.start_s),
                    end_s=float(span.end_s),
                    kind="slide",
                    label=label,
                    text=text.strip(),
                    notes=(slide.notes or "").strip(),
                    image_path=img,
                )
            )
        else:
            thumb = None
            if not metadata_only and span.thumbnail is not None and span.thumbnail.is_file():
                thumb = span.thumbnail
            raw_spans.append(
                _VisualSpan(
                    start_s=float(span.start_s),
                    end_s=float(span.end_s),
                    kind="speaker",
                    label="Speaker View",
                    text="",
                    image_path=thumb,
                )
            )

    if not raw_spans and not utterances and (duration_s is None or duration_s <= 0):
        raise VideoReconstructError(f"{src.path.name} has no processed timeline or transcript metadata to reconstruct")

    plan = _build_plan(
        title=src.path.name,
        raw_duration_s=duration_s,
        raw_spans=raw_spans,
        utterances=utterances,
        audio_path=audio_path,
        force_metadata=metadata_only,
    )
    return _execute_plan(plan, target)


def reconstruct_manifest_video(
    manifest_or_package: Path,
    target: Path,
    *,
    metadata_only: bool = False,
) -> ReconstructedVideoReport:
    """Reconstruct an MP4 video directly from a `.ffdrive` package directory or standalone `manifest.json` file,
    even if PostgreSQL, the original video, `audio.opus`, and `slides/` images have all been deleted."""
    source_path = Path(manifest_or_package).resolve()
    manifest_file = source_path / "manifest.json" if source_path.is_dir() else source_path
    if not manifest_file.is_file():
        raise VideoReconstructError(f"no manifest.json found at {source_path}")
    manifest = _read_manifest(manifest_file)
    if manifest is None:
        raise VideoReconstructError(f"{manifest_file} is not a valid ffdrive manifest")

    src_meta = manifest.get("source") or {}
    if src_meta.get("kind") != "recording":
        raise VideoReconstructError(f"{src_meta.get('name', manifest_file.name)} is not a recording manifest")

    base_dir = manifest_file.parent
    title = str(src_meta.get("name") or base_dir.stem or "Recording")
    raw_duration = float(src_meta["duration_s"]) if src_meta.get("duration_s") is not None else None

    audio_path: Path | None = None
    audio_rel = manifest.get("audio")
    if not metadata_only and isinstance(audio_rel, str):
        cand = (base_dir / audio_rel).resolve()
        if cand.is_relative_to(base_dir) and cand.is_file():
            audio_path = cand

    utterances = [
        _Utterance(
            start_s=max(0.0, float(s["start"])),
            end_s=max(float(s["start"]), float(s["end"])),
            text=str(s.get("text") or "").strip(),
            speaker=s.get("speaker"),
        )
        for s in manifest.get("sentences", ())
        if str(s.get("text") or "").strip()
    ]

    raw_spans: list[_VisualSpan] = []
    for idx, slide_entry in enumerate(manifest.get("slides", ()), start=1):
        text = str(slide_entry.get("read_text") or slide_entry.get("text") or "").strip()
        notes = str(slide_entry.get("notes") or "").strip()
        page_label = _manifest_slide_label(slide_entry, idx)
        img_path, pdf_page = (None, None) if metadata_only else _manifest_slide_visual(slide_entry, base_dir)
        for pair in slide_entry.get("spans", ()):
            if isinstance(pair, list) and len(pair) == 2 and float(pair[1]) > float(pair[0]):
                raw_spans.append(
                    _VisualSpan(
                        start_s=float(pair[0]),
                        end_s=float(pair[1]),
                        kind="slide",
                        label=page_label,
                        text=text,
                        notes=notes,
                        image_path=img_path,
                        pdf_page=pdf_page,
                    )
                )

    for sp in manifest.get("speaker_only", ()):
        start_s, end_s = float(sp.get("start", 0.0)), float(sp.get("end", 0.0))
        if end_s <= start_s:
            continue
        thumb = None
        rel_thumb = sp.get("thumbnail")
        if not metadata_only and isinstance(rel_thumb, str):
            cand = (base_dir / rel_thumb).resolve()
            if cand.is_relative_to(base_dir) and cand.is_file():
                thumb = cand
        raw_spans.append(
            _VisualSpan(
                start_s=start_s,
                end_s=end_s,
                kind="speaker",
                label="Speaker View",
                text="",
                image_path=thumb,
            )
        )

    plan = _build_plan(
        title=title,
        raw_duration_s=raw_duration,
        raw_spans=raw_spans,
        utterances=utterances,
        audio_path=audio_path,
        force_metadata=metadata_only,
    )
    return _execute_plan(plan, Path(target).resolve())


# --- timeline planning ------------------------------------------------------------------------------------------------

def _build_plan(
    *,
    title: str,
    raw_duration_s: float | None,
    raw_spans: list[_VisualSpan],
    utterances: list[_Utterance],
    audio_path: Path | None,
    force_metadata: bool,
) -> _VideoPlan:
    if shutil.which("ffmpeg") is None:
        raise VideoReconstructError("ffmpeg is required to encode reconstructed MP4 videos")

    sorted_utt = sorted(utterances, key=lambda u: (u.start_s, u.end_s))
    max_point = max(
        [raw_duration_s or 0.0]
        + [s.end_s for s in raw_spans]
        + [max(u.end_s, u.start_s + 1.2) for u in sorted_utt]
    )
    duration_s = max(round(max_point, 3), 1.0)
    spans = _normalize_visual_timeline(raw_spans, sorted_utt, duration_s)
    return _VideoPlan(
        title=title,
        duration_s=duration_s,
        spans=spans,
        utterances=sorted_utt,
        audio_path=None if force_metadata else audio_path,
        force_metadata=force_metadata,
    )


def _normalize_visual_timeline(
    raw_spans: list[_VisualSpan],
    utterances: list[_Utterance],
    duration_s: float,
) -> list[_VisualSpan]:
    ordered = sorted(raw_spans, key=lambda s: (s.start_s, s.end_s))
    result: list[_VisualSpan] = []
    cursor = 0.0

    for span in ordered:
        s0 = max(cursor, min(duration_s, span.start_s))
        s1 = max(s0, min(duration_s, span.end_s))
        if s0 - cursor >= 0.15:
            result.extend(_discussion_spans(cursor, s0, utterances))
            cursor = s0
        if s1 - s0 >= 0.08:
            spoken = _spoken_between(utterances, s0, s1)
            filled_text = span.text or spoken
            result.append(
                _VisualSpan(
                    start_s=cursor,
                    end_s=s1,
                    kind=span.kind,
                    label=span.label,
                    text=filled_text,
                    notes=span.notes,
                    image_path=span.image_path,
                    pdf_page=span.pdf_page,
                )
            )
            cursor = s1

    if duration_s - cursor >= 0.15 or not result:
        result.extend(_discussion_spans(cursor, duration_s, utterances))

    # Snap final segment cleanly to duration_s so concat duration matches audio track.
    if result and abs(result[-1].end_s - duration_s) > 1e-4:
        last = result[-1]
        result[-1] = _VisualSpan(
            start_s=last.start_s,
            end_s=duration_s,
            kind=last.kind,
            label=last.label,
            text=last.text,
            notes=last.notes,
            image_path=last.image_path,
            pdf_page=last.pdf_page,
        )
    return result


def _discussion_spans(start_s: float, end_s: float, utterances: list[_Utterance]) -> list[_VisualSpan]:
    """Fill a slide-free interval `[start_s, end_s]` with ~18s spoken-transcript cards."""
    if end_s - start_s <= 20.0:
        return [
            _VisualSpan(
                start_s=start_s,
                end_s=end_s,
                kind="discussion",
                label="Spoken Discussion",
                text=_spoken_between(utterances, start_s, end_s),
            )
        ]
    out: list[_VisualSpan] = []
    t = start_s
    while t < end_s - 0.05:
        nxt = min(end_s, t + 18.0)
        if end_s - nxt < 4.0:
            nxt = end_s
        out.append(
            _VisualSpan(
                start_s=t,
                end_s=nxt,
                kind="discussion",
                label="Spoken Discussion",
                text=_spoken_between(utterances, t, nxt),
            )
        )
        t = nxt
    return out


def _spoken_between(utterances: list[_Utterance], start_s: float, end_s: float) -> str:
    lines: list[str] = []
    for u in utterances:
        overlap = min(end_s, max(u.end_s, u.start_s + 0.05)) - max(start_s, u.start_s)
        if overlap > 0:
            prefix = f"{u.speaker}: " if u.speaker else ""
            lines.append(f"{prefix}{u.text}")
    return "\n".join(lines)


# --- rendering, TTS synthesis & MP4 muxing ---------------------------------------------------------------------------

def _execute_plan(plan: _VideoPlan, target: Path) -> ReconstructedVideoReport:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ffdrive-reconstruct-") as tmp:
        work = Path(tmp)
        frame_entries: list[tuple[Path, float]] = []
        used_images = 0
        used_cards = 0

        for idx, seg in enumerate(plan.spans):
            dur = max(0.08, seg.end_s - seg.start_s)
            png_path = work / f"seg_{idx:04d}.png"
            if not plan.force_metadata:
                if seg.image_path is not None and seg.image_path.is_file() and _render_image_frame(seg.image_path, png_path):
                    used_images += 1
                    frame_entries.append((png_path, dur))
                    continue
                if seg.pdf_page is not None and _render_pdf_page_frame(seg.pdf_page[0], seg.pdf_page[1], png_path, work):
                    used_images += 1
                    frame_entries.append((png_path, dur))
                    continue
            _render_metadata_card(seg, plan.title, plan.duration_s, png_path)
            used_cards += 1
            frame_entries.append((png_path, dur))

        if plan.audio_path is not None and plan.audio_path.is_file():
            audio_file = plan.audio_path
            audio_source: AudioSource = "original_opus"
        else:
            audio_file = work / "synthesized.wav"
            audio_source = _build_tts_or_silent_wav(plan.utterances, plan.duration_s, audio_file, work)

        srt_file: Path | None = None
        if plan.utterances:
            srt_file = work / "subtitles.srt"
            _write_srt(plan.utterances, plan.duration_s, srt_file)

        staged = target.parent / f".{target.stem}.{os.getpid()}.building.mp4"
        try:
            _encode_mp4(frame_entries, audio_file, srt_file, plan.duration_s, staged)
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)

    visual_source: VisualSource = (
        "slides" if used_cards == 0 else ("metadata_cards" if used_images == 0 else "mixed")
    )
    if plan.force_metadata or (visual_source == "metadata_cards" and audio_source != "original_opus"):
        mode: ReconstructMode = "metadata_only"
    elif visual_source == "slides" and audio_source == "original_opus":
        mode = "package"
    else:
        mode = "hybrid"

    return ReconstructedVideoReport(
        output_path=target,
        duration_s=plan.duration_s,
        size_bytes=target.stat().st_size,
        mode=mode,
        visual_source=visual_source,
        audio_source=audio_source,
        sections=len(plan.spans),
        sentences=len(plan.utterances),
    )


def _render_image_frame(src_img: Path, out_png: Path) -> bool:
    """Letterbox an existing slide/thumbnail image cleanly onto a 1280x720 dark canvas."""
    try:
        with Image.open(src_img) as raw:
            rgb = raw.convert("RGB")
            scale = min(FRAME_W / max(1, rgb.width), FRAME_H / max(1, rgb.height))
            nw = max(1, int(round(rgb.width * scale)))
            nh = max(1, int(round(rgb.height * scale)))
            resized = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
            canvas = Image.new("RGB", (FRAME_W, FRAME_H), (15, 23, 42))
            canvas.paste(resized, ((FRAME_W - nw) // 2, (FRAME_H - nh) // 2))
            canvas.save(out_png, format="PNG")
            return True
    except Exception:
        return False


def _render_metadata_card(seg: _VisualSpan, title: str, duration_s: float, out_png: Path) -> None:
    """Render a crisp 1280x720 vector presentation or transcript card from text + timestamps alone."""
    with pymupdf.open() as doc:
        page = doc.new_page(width=FRAME_W, height=FRAME_H)
        # Outer dark slate bezel
        page.draw_rect(pymupdf.Rect(0, 0, FRAME_W, FRAME_H), color=None, fill=(0.06, 0.09, 0.16))

        time_badge = f"{clock(seg.start_s)} – {clock(seg.end_s)}"
        clean_title = title if len(title) <= 58 else f"{title[:28]}…{title[-27:]}"

        if seg.kind == "slide":
            # Crisp paper card + cobalt header bar
            page.draw_rect(pymupdf.Rect(44, 32, FRAME_W - 44, 666), color=None, fill=(0.975, 0.98, 0.99))
            page.draw_rect(pymupdf.Rect(44, 32, FRAME_W - 44, 82), color=None, fill=(0.11, 0.24, 0.54))
            _fit_textbox(
                page,
                pymupdf.Rect(68, 44, 930, 74),
                f"{seg.label}   ·   {clean_title}",
                max_pt=16,
                min_pt=11,
                bold=True,
                color=(1.0, 1.0, 1.0),
            )
            _fit_textbox(
                page,
                pymupdf.Rect(940, 44, FRAME_W - 68, 74),
                time_badge,
                max_pt=15,
                min_pt=11,
                bold=False,
                color=(0.86, 0.91, 1.0),
                align=pymupdf.TEXT_ALIGN_RIGHT,
            )

            lines = [ln.strip() for ln in seg.text.splitlines() if ln.strip()]
            headline = lines[0] if lines else seg.label
            body_lines = lines[1:]
            if not body_lines and seg.notes:
                body_lines = [f"Notes: {ln.strip()}" for ln in seg.notes.splitlines() if ln.strip()]

            _fit_textbox(
                page,
                pymupdf.Rect(80, 102, FRAME_W - 80, 192),
                headline,
                max_pt=30,
                min_pt=17,
                bold=True,
                color=(0.08, 0.12, 0.20),
            )
            page.draw_line(pymupdf.Point(80, 202), pymupdf.Point(FRAME_W - 80, 202), color=(0.82, 0.85, 0.90), width=1.2)

            if body_lines:
                formatted = "\n\n".join(
                    ln if ln.startswith(("•", "-", "*")) or (ln[:2].isdigit()) else f"•  {ln}"
                    for ln in body_lines
                )
                _fit_textbox(
                    page,
                    pymupdf.Rect(84, 220, FRAME_W - 84, 642),
                    formatted,
                    max_pt=21,
                    min_pt=11,
                    bold=False,
                    color=(0.15, 0.20, 0.28),
                )
        else:
            # Studio transcript card when no slide was shown on screen
            page.draw_rect(pymupdf.Rect(44, 32, FRAME_W - 44, 666), color=None, fill=(0.11, 0.15, 0.23))
            page.draw_rect(pymupdf.Rect(44, 32, FRAME_W - 44, 82), color=None, fill=(0.15, 0.21, 0.32))
            _fit_textbox(
                page,
                pymupdf.Rect(68, 44, 930, 74),
                f"{seg.label}   ·   {clean_title}",
                max_pt=16,
                min_pt=11,
                bold=True,
                color=(0.94, 0.96, 0.99),
            )
            _fit_textbox(
                page,
                pymupdf.Rect(940, 44, FRAME_W - 68, 74),
                time_badge,
                max_pt=15,
                min_pt=11,
                bold=False,
                color=(0.72, 0.80, 0.92),
                align=pymupdf.TEXT_ALIGN_RIGHT,
            )
            transcript_body = seg.text.strip() or "(No speech recorded during this interval)"
            _fit_textbox(
                page,
                pymupdf.Rect(88, 124, FRAME_W - 88, 636),
                transcript_body,
                max_pt=24,
                min_pt=12,
                bold=False,
                color=(0.92, 0.95, 0.98),
            )

        # Progress bar + explicit provenance watermark
        track_x0, track_x1 = 44.0, 780.0
        frac = min(1.0, max(0.0, seg.end_s / max(duration_s, 0.001)))
        page.draw_rect(pymupdf.Rect(track_x0, 684, track_x1, 692), color=None, fill=(0.18, 0.23, 0.32))
        if frac > 0:
            page.draw_rect(
                pymupdf.Rect(track_x0, 684, track_x0 + (track_x1 - track_x0) * frac, 692),
                color=None,
                fill=(0.23, 0.51, 0.96),
            )
        _fit_textbox(
            page,
            pymupdf.Rect(800, 676, FRAME_W - 44, 706),
            "Reconstructed from text & timing metadata",
            max_pt=12,
            min_pt=10,
            bold=False,
            color=(0.64, 0.70, 0.80),
            align=pymupdf.TEXT_ALIGN_RIGHT,
        )

        pix = page.get_pixmap(alpha=False)
        pix.save(str(out_png))


def _fit_textbox(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    text: str,
    *,
    max_pt: float,
    min_pt: float,
    bold: bool,
    color: tuple[float, float, float],
    align: int = pymupdf.TEXT_ALIGN_LEFT,
) -> None:
    if not text.strip():
        return
    fontname = "hebo" if bold else "helv"
    pt = max_pt
    while pt >= min_pt - 1e-6:
        if page.insert_textbox(rect, text, fontsize=pt, fontname=fontname, color=color, align=align) >= 0:
            return
        pt *= 0.86

    # Guarantee large OCR dumps never leave an empty slide: binary-search the longest prefix that fits at min_pt.
    lo, hi, best = 1, len(text), text[:40] + "…"
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = text[:mid].rstrip() + "…"
        with pymupdf.open() as probe_doc:
            probe_page = probe_doc.new_page(width=FRAME_W, height=FRAME_H)
            fits = probe_page.insert_textbox(rect, candidate, fontsize=min_pt, fontname=fontname) >= 0
        if fits:
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
    page.insert_textbox(rect, best, fontsize=min_pt, fontname=fontname, color=color, align=align)


def _build_tts_or_silent_wav(
    utterances: list[_Utterance],
    duration_s: float,
    out_wav: Path,
    work_dir: Path,
) -> AudioSource:
    total_samples = max(1, int(round(duration_s * AUDIO_HZ)))
    timeline = np.zeros(total_samples, dtype=np.int32)

    say_bin = shutil.which("say")
    espeak_bin = shutil.which("espeak-ng") or shutil.which("espeak")
    if not utterances or (say_bin is None and espeak_bin is None):
        _write_wav(out_wav, timeline)
        return "silent"

    tasks: list[tuple[int, int, int, str, int]] = []
    for idx, u in enumerate(utterances):
        start_sample = min(total_samples - 1, max(0, int(round(u.start_s * AUDIO_HZ))))
        next_start_s = utterances[idx + 1].start_s if idx + 1 < len(utterances) else duration_s
        slot_s = max(0.4, min(duration_s - u.start_s, max(u.end_s - u.start_s, next_start_s - u.start_s)))
        max_samples = max(1, min(total_samples - start_sample, int(round(slot_s * AUDIO_HZ))))
        words = max(1, len(u.text.split()))
        wpm = max(175, min(290, int((words / max(slot_s, 0.5)) * 62)))
        spoken = f"{u.speaker}. {u.text}" if u.speaker and idx == 0 else u.text
        tasks.append((idx, start_sample, max_samples, spoken, wpm))

    def render_one(item: tuple[int, int, int, str, int]) -> tuple[int, int, np.ndarray | None]:
        idx, start_sample, max_samples, text, wpm = item
        txt_file = work_dir / f"tts_{idx:04d}.txt"
        txt_file.write_text(text, encoding="utf-8")
        raw_audio = work_dir / f"tts_{idx:04d}{'.aiff' if say_bin else '.wav'}"
        try:
            if say_bin:
                subprocess.run(
                    [say_bin, "-r", str(wpm), "-f", str(txt_file), "-o", str(raw_audio)],
                    check=True,
                    capture_output=True,
                    timeout=30,
                )
            else:
                assert espeak_bin is not None
                subprocess.run(
                    [espeak_bin, "-s", str(wpm), "-f", str(txt_file), "-w", str(raw_audio)],
                    check=True,
                    capture_output=True,
                    timeout=30,
                )
            pcm_bytes = subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
                    "-i", str(raw_audio),
                    "-f", "s16le", "-acodec", "pcm_s16le", "-ac", "1", "-ar", str(AUDIO_HZ), "-",
                ],
                check=True,
                capture_output=True,
                timeout=30,
            ).stdout
            samples = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.int32)
            if len(samples) > max_samples:
                samples = samples[:max_samples].copy()
                fade = min(len(samples), AUDIO_HZ // 40)  # 25 ms fade-out prevents clicks when trimmed
                if fade > 1:
                    ramp = np.linspace(1.0, 0.0, fade, dtype=np.float32)
                    samples[-fade:] = (samples[-fade:] * ramp).astype(np.int32)
            return start_sample, max_samples, samples
        except Exception:
            return start_sample, max_samples, None
        finally:
            txt_file.unlink(missing_ok=True)
            raw_audio.unlink(missing_ok=True)

    synthesized_any = False
    with ThreadPoolExecutor(max_workers=4) as pool:
        for start_sample, _, samples in pool.map(render_one, tasks):
            if samples is not None and len(samples) > 0:
                end_sample = min(total_samples, start_sample + len(samples))
                timeline[start_sample:end_sample] += samples[: end_sample - start_sample]
                synthesized_any = True

    _write_wav(out_wav, timeline)
    return "synthesized_tts" if synthesized_any else "silent"


def _write_wav(path: Path, samples_i32: np.ndarray) -> None:
    clipped = np.clip(samples_i32, -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(AUDIO_HZ)
        wf.writeframes(clipped.tobytes())


def _write_srt(utterances: list[_Utterance], duration_s: float, out_srt: Path) -> None:
    blocks: list[str] = []
    for idx, u in enumerate(utterances, start=1):
        start_s = min(duration_s, max(0.0, u.start_s))
        next_start = utterances[idx].start_s if idx < len(utterances) else duration_s
        end_s = max(start_s + 0.35, u.end_s)
        if next_start > start_s + 0.15:
            end_s = min(end_s, next_start)
        end_s = min(duration_s, end_s)
        if end_s <= start_s:
            continue
        label = f"[{u.speaker}] {u.text}" if u.speaker else u.text
        blocks.append(f"{idx}\n{_srt_timestamp(start_s)} --> {_srt_timestamp(end_s)}\n{label}\n")
    out_srt.write_text("\n".join(blocks), encoding="utf-8")


def _srt_timestamp(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _encode_mp4(
    frame_entries: list[tuple[Path, float]],
    audio_file: Path,
    srt_file: Path | None,
    duration_s: float,
    out_mp4: Path,
) -> None:
    concat_file = out_mp4.parent / f".{out_mp4.stem}.concat.txt"
    lines: list[str] = []
    for img_path, dur in frame_entries:
        escaped = img_path.as_posix().replace("'", "'\\''")
        lines.append(f"file '{escaped}'\nduration {dur:.6f}\n")
    last_escaped = frame_entries[-1][0].as_posix().replace("'", "'\\''")
    lines.append(f"file '{last_escaped}'\n")
    concat_file.write_text("".join(lines), encoding="utf-8")

    cmd: list[str] = [
        "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", str(concat_file),
        "-i", str(audio_file),
    ]
    if srt_file is not None and srt_file.stat().st_size > 0:
        cmd += ["-i", str(srt_file)]

    cmd += [
        "-map", "0:v:0",
        "-map", "1:a:0",
    ]
    if srt_file is not None and srt_file.stat().st_size > 0:
        cmd += ["-map", "2:0", "-c:s", "mov_text", "-metadata:s:s:0", "language=eng"]

    cmd += [
        "-vf", f"fps={VIDEO_FPS},scale={FRAME_W}:{FRAME_H},format=yuv420p",
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage", "-crf", "24",
        "-c:a", "aac", "-b:a", "64k", "-ar", str(AUDIO_HZ), "-ac", "1",
        "-movflags", "+faststart",
        "-t", f"{duration_s:.3f}",
        str(out_mp4),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=max(120.0, duration_s * 2.0))
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode("utf-8", errors="replace").strip() or "ffmpeg failed"
        raise VideoReconstructError(f"could not encode reconstructed MP4: {detail}") from exc
    finally:
        concat_file.unlink(missing_ok=True)


# --- small catalogue & manifest helpers -------------------------------------------------------------------------------

def _read_manifest(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _catalogue_duration(catalogue: Catalogue, recording_id: int, manifest: dict | None) -> float | None:
    if manifest is not None and (manifest.get("source") or {}).get("duration_s") is not None:
        return float(manifest["source"]["duration_s"])
    for entry in catalogue.last_run_log(recording_id):
        if entry.event == "file" and isinstance(entry.data, dict) and entry.data.get("duration_s") is not None:
            return float(entry.data["duration_s"])
    return None


def _safe_slide_picture(catalogue: Catalogue, slide_id: int, data_dir: Path) -> Path | None:
    try:
        return slide_picture(catalogue, slide_id, data_dir)
    except Exception:
        return None


def _manifest_slide_label(slide_entry: dict, fallback_idx: int) -> str:
    for key in PAGE_KEYS.values():
        ref = slide_entry.get(key)
        if isinstance(ref, dict) and ref.get("page") is not None:
            return f"Page {ref['page']}"
    return f"Slide {fallback_idx}"


def _render_pdf_page_frame(pdf_path: Path, page_no: int, out_png: Path, work_dir: Path) -> bool:
    if not pdf_path.is_file() or page_no < 1:
        return False
    raw_png = work_dir / f"pdf_p{page_no}.png"
    try:
        with pymupdf.open(pdf_path) as doc:
            if page_no > doc.page_count:
                return False
            zoom = FRAME_W / max(1.0, doc[page_no - 1].rect.width)
            doc[page_no - 1].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).save(str(raw_png))
        return _render_image_frame(raw_png, out_png)
    except Exception:
        return False
    finally:
        raw_png.unlink(missing_ok=True)


def _manifest_slide_visual(slide_entry: dict, base_dir: Path) -> tuple[Path | None, tuple[Path, int] | None]:
    rel = slide_entry.get("image")
    if isinstance(rel, str):
        cand = (base_dir / rel).resolve()
        if cand.is_relative_to(base_dir) and cand.is_file():
            return cand, None
    pdf_ref = slide_entry.get("pdf")
    if isinstance(pdf_ref, dict) and isinstance(pdf_ref.get("path"), str) and isinstance(pdf_ref.get("page"), int):
        pdf_path = Path(pdf_ref["path"])
        page_no = int(pdf_ref["page"])
        if pdf_path.is_file() and page_no >= 1:
            return None, (pdf_path, page_no)
    return None, None
