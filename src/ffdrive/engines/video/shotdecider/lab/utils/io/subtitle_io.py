"""Sidecar & embedded subtitle extraction and clean SRT/WebVTT parsing."""

from __future__ import annotations

import html
import re
import subprocess
from pathlib import Path

from ffdrive.engines.video.shotdecider.lab.contracts.schemas import RawSubtitleCue
from ffdrive.engines.video.shotdecider.lab.utils.io.env_tools import ensure_media_tools

_TIMECODE_LINE_RE = re.compile(
    r"(?P<start>(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{1,3})\s*-->\s*(?P<end>(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{1,3})"
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_ASS_TAG_RE = re.compile(r"\{\\[^}]+\}")


def _parse_timestamp_s(ts: str) -> float:
    parts = ts.replace(",", ".").split(":")
    if len(parts) == 3:
        h, m, s = int(parts[0]), int(parts[1]), float(parts[2])
    else:
        h, m, s = 0, int(parts[0]), float(parts[1])
    return round(h * 3600 + m * 60 + s, 3)


def _clean_cue_text(raw_lines: list[str]) -> str:
    cleaned: list[str] = []
    for ln in raw_lines:
        txt = html.unescape(ln)
        txt = _HTML_TAG_RE.sub("", txt)
        txt = _ASS_TAG_RE.sub("", txt).strip()
        if txt:
            cleaned.append(txt)
    return " ".join(cleaned).strip()


def find_external_subtitle(video_path: Path) -> Path | None:
    """Locate matching sidecar `.srt` or `.vtt` file next to `video_path`."""
    parent = video_path.parent
    stem = video_path.stem
    # Exact match first, then language-tagged variants (e.g. video.zh.srt, video.en.vtt)
    for ext in (".srt", ".vtt"):
        exact = parent / f"{stem}{ext}"
        if exact.exists() and exact.stat().st_size > 16:
            return exact

    matches = sorted(
        p for ext in ("*.srt", "*.vtt")
        for p in parent.glob(f"{stem}.*{ext[1:]}")
        if p.stat().st_size > 16
    )
    return matches[0] if matches else None


def extract_embedded_subtitle(video_path: Path, stream_index: int, out_srt_path: Path) -> Path | None:
    """Demux an embedded text subtitle track into `out_srt_path` via FFmpeg."""
    ffmpeg_bin, _ = ensure_media_tools()
    out_srt_path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-v", "error",
            "-i", str(video_path),
            "-map", f"0:{stream_index}",
            "-f", "srt",
            str(out_srt_path),
        ],
        capture_output=True,
    )
    if proc.returncode != 0 or not out_srt_path.exists() or out_srt_path.stat().st_size < 16:
        out_srt_path.unlink(missing_ok=True)
        return None
    return out_srt_path


def parse_subtitle_file(sub_path: Path) -> tuple[RawSubtitleCue, ...]:
    """Parse UTF-8/UTF-8-SIG `.srt` or `.vtt` subtitle file into RawSubtitleCue records."""
    content = sub_path.read_text(encoding="utf-8-sig", errors="replace")
    blocks = re.split(r"\r?\n\r?\n+", content.strip())
    cues: list[RawSubtitleCue] = []

    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        if lines[0].upper().startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue

        tc_idx = -1
        tc_match = None
        for idx, ln in enumerate(lines[:3]):
            m = _TIMECODE_LINE_RE.search(ln)
            if m:
                tc_idx = idx
                tc_match = m
                break
        if tc_match is None:
            continue

        start_s = _parse_timestamp_s(tc_match.group("start"))
        end_s = _parse_timestamp_s(tc_match.group("end"))
        if end_s <= start_s:
            continue

        text = _clean_cue_text(lines[tc_idx + 1 :])
        if text:
            cues.append(RawSubtitleCue(start_s=start_s, end_s=end_s, text=text))

    return tuple(cues)