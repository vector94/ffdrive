"""Transcripts that come with a recording: subtitles inside the file, or a .vtt or .srt file beside it."""

from __future__ import annotations

import html
import re
from pathlib import Path

from ffdrive.core.models import Sentence

_TIME = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})")
_SPEAKER = re.compile(r"<v(?:\.[^\s>]+)*\s+([^>]+)>")
_TAG = re.compile(r"<[^>]*>")


def _seconds(match: re.Match) -> float:
    hours, minutes, seconds, millis = match.groups()
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + int(millis) / 1000


def load_transcript(path: Path) -> list[Sentence]:
    """The cues of an .srt or .vtt file as sentences, keeping WebVTT speaker names (<v Name>)."""
    content = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    sentences: list[Sentence] = []
    for block in re.split(r"\n\s*\n", content):
        lines = block.strip().split("\n")
        timing = next((n for n, line in enumerate(lines) if "-->" in line), None)
        if timing is None:
            continue  # the WEBVTT header, a NOTE or STYLE block
        times = list(_TIME.finditer(lines[timing]))
        if len(times) < 2:
            continue
        raw = " ".join(lines[timing + 1:])
        speaker = _SPEAKER.search(raw)
        text = " ".join(html.unescape(_TAG.sub("", raw)).split())
        if text:
            sentences.append(Sentence(_seconds(times[0]), _seconds(times[1]), text,
                                      speaker=speaker.group(1).strip() if speaker else None))
    return sentences
