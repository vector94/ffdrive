"""The kinds of file the app can process, told apart by their extension.

Kept light: the scanner uses it, and must not load the processing steps (OpenCV).
"""

from __future__ import annotations

from pathlib import Path

PDF_TYPES = {".pdf"}
RECORDING_TYPES = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".wmv", ".m4a", ".mp3", ".wav", ".aac", ".ogg",
                   ".flac"}


def kind_of(path: Path) -> str | None:
    """"pdf" or "recording" for a file the app can process, else None."""
    suffix = path.suffix.lower()
    return "pdf" if suffix in PDF_TYPES else "recording" if suffix in RECORDING_TYPES else None


def content_kind(path: Path) -> str:
    """The kind of content a file holds, from its extension: pdf, pptx, recording or other."""
    return kind_of(path) or ("pptx" if path.suffix.lower() == ".pptx" else "other")
