"""The kinds of file the app can process, told apart by their extension, and why a deck cannot be read.

Kept light: the scanner uses it, and must not load the processing steps (OpenCV).
"""

from __future__ import annotations

from pathlib import Path

PDF_TYPES = {".pdf"}
DECK_TYPES = {".pptx"}  # decks have their own pipeline (processing/decks.py): slide pictures, notes, versions
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp"}
TEXT_TYPES = {".txt", ".md", ".html", ".htm", ".xhtml", ".svg"}  # text and web pages, laid out as pages by PyMuPDF
EBOOK_TYPES = {".epub", ".xps", ".fb2", ".mobi", ".cbz"}  # e-books and comic archives, opened by PyMuPDF
OFFICE_TYPES = {".docx", ".xlsx", ".odt", ".odp"}  # turned into a PDF by LibreOffice first; decks are DECK_TYPES
MAIL_TYPES = {".msg"}  # Outlook MAPI messages and exported Teams meeting chats
DOCUMENT_TYPES = TEXT_TYPES | EBOOK_TYPES | OFFICE_TYPES | MAIL_TYPES
RECORDING_TYPES = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".wmv", ".m4a", ".mp3", ".wav", ".aac", ".ogg",
                   ".flac"}

PAGED_KINDS = ("pdf", "pptx", "document", "image")  # read page by page; every other kind the app processes is a recording

OLD_OFFICE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # how a password-protected or pre-2007 Office file starts
NOT_A_DECK = "not a PowerPoint file, or damaged"
LOCKED_OR_OLD_DECK = "password-protected, or saved in an older PowerPoint format"


def kind_of(path: Path) -> str | None:
    """The kind of a file the app can process: pdf, pptx, document, image or recording; None for any other file."""
    suffix = path.suffix.lower()
    if suffix in PDF_TYPES:
        return "pdf"
    if suffix in DECK_TYPES:
        return "pptx"
    if suffix in DOCUMENT_TYPES:
        return "document"
    if suffix in IMAGE_TYPES:
        return "image"
    return "recording" if suffix in RECORDING_TYPES else None


def content_kind(path: Path) -> str:
    """The kind of content a file holds, from its extension: pdf, pptx, document, image, recording or other."""
    return kind_of(path) or "other"
