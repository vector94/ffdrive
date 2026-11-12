"""The kinds of file the app can process, told apart by their extension.

Kept light: the scanner uses it, and must not load the processing steps (OpenCV).
"""

from __future__ import annotations

from pathlib import Path

PDF_TYPES = {".pdf"}
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp"}
TEXT_TYPES = {".txt", ".md", ".html", ".htm", ".xhtml", ".svg"}  # 文本和网页，PyMuPDF 直接排成页
EBOOK_TYPES = {".epub", ".xps", ".fb2", ".mobi", ".cbz"}  # 电子书和漫画压缩包，PyMuPDF 直接打开
OFFICE_TYPES = {".docx", ".pptx", ".xlsx", ".odt", ".odp"}  # 先用 LibreOffice 转成 PDF
DOCUMENT_TYPES = TEXT_TYPES | EBOOK_TYPES | OFFICE_TYPES
RECORDING_TYPES = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".wmv", ".m4a", ".mp3", ".wav", ".aac", ".ogg",
                   ".flac"}

PAGED_KINDS = ("pdf", "document", "image")  # 按页读取的三类文件；其余能处理的文件都是录像


def kind_of(path: Path) -> str | None:
    """能处理的文件的类别：pdf、document、image 或 recording；不能处理的文件给 None。"""
    suffix = path.suffix.lower()
    if suffix in PDF_TYPES:
        return "pdf"
    if suffix in DOCUMENT_TYPES:
        return "document"
    if suffix in IMAGE_TYPES:
        return "image"
    return "recording" if suffix in RECORDING_TYPES else None


def content_kind(path: Path) -> str:
    """文件内容的类别，按扩展名：pdf、document、image、recording 或 other。"""
    return kind_of(path) or "other"
