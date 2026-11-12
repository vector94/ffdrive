"""The kinds of file the app can process, told apart by their extension, and why a deck cannot be read.

Kept light: the scanner uses it, and must not load the processing steps (OpenCV).
"""

from __future__ import annotations

from pathlib import Path

PDF_TYPES = {".pdf"}
DECK_TYPES = {".pptx"}
RECORDING_TYPES = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".wmv", ".m4a", ".mp3", ".wav", ".aac", ".ogg",
                   ".flac"}

OLD_OFFICE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # how a password-protected or pre-2007 Office file starts
NOT_A_DECK = "not a PowerPoint file, or damaged"
LOCKED_OR_OLD_DECK = "password-protected, or saved in an older PowerPoint format"


def kind_of(path: Path) -> str | None:
    """"pdf", "pptx" or "recording" for a file the app can process, else None."""
    suffix = path.suffix.lower()
    if suffix in PDF_TYPES:
        return "pdf"
    if suffix in DECK_TYPES:
        return "pptx"
    return "recording" if suffix in RECORDING_TYPES else None


def content_kind(path: Path) -> str:
    """The kind of content a file holds, from its extension: pdf, pptx, recording or other."""
    return kind_of(path) or "other"
