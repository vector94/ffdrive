"""Large-file thresholds and scan-time structural media inspection.

Kept light: the scanner imports this module, so OpenCV must never load here.
"""

from __future__ import annotations

import json
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pymupdf
from PIL import Image, UnidentifiedImageError

from ffdrive.core.kinds import IMAGE_TYPES, RECORDING_TYPES
from ffdrive.storage.properties import file_properties, recording_properties

MEDIA_INFO_VERSION = 2  # 2: with `properties`, what the file says about itself; a scan reads older ones again

# Minimum size (in decimal bytes) for each content kind to count as a large file.
LARGE_BYTES: dict[str, int] = {
    "recording": 200_000_000,
    "pdf": 20_000_000,
    "document": 20_000_000,
    "image": 5_000_000,
    "other": 100_000_000,
}

ZIP_DOCUMENT_TYPES = {".docx", ".pptx", ".xlsx", ".xps", ".odt", ".odp", ".epub", ".cbz"}
_EMBEDDED_MEDIA_TYPES = IMAGE_TYPES | RECORDING_TYPES | {".emf", ".wmf", ".svg"}


def is_large(size_bytes: int, kind: str, thresholds: dict[str, int] = LARGE_BYTES) -> bool:
    """Whether a file of `kind` and `size_bytes` reaches its large-file threshold."""
    limit = thresholds.get(kind, thresholds.get("other", size_bytes + 1))
    return size_bytes >= limit


def inspect_media(path: Path, kind: str) -> dict[str, Any]:
    """Read structural details of a file once per unique content during scanning.

    Never raises on damaged or unsupported files: unreadable media returns
    `{"v": MEDIA_INFO_VERSION, "unreadable": reason}` so scanning records the file without failing. `properties`, when
    the file carries any, holds what it says about itself (storage/properties.py).
    """
    try:
        if kind == "recording":
            return _inspect_recording(path)
        if kind == "image":
            info = _inspect_image(path)
        elif kind == "pdf":
            info = _inspect_pdf(path)
        elif kind == "document":
            info = _inspect_document(path)
        else:
            info = {"v": MEDIA_INFO_VERSION}
    except OSError as error:
        return {"v": MEDIA_INFO_VERSION, "unreadable": error.strerror or str(error)}
    return _with_properties(info, file_properties(path, kind) if "unreadable" not in info else {})


def _with_properties(info: dict[str, Any], properties: dict[str, Any]) -> dict[str, Any]:
    """The media details with `properties`, what the file says about itself, when it says anything."""
    return info | {"properties": properties} if properties else info


def _inspect_recording(path: Path) -> dict[str, Any]:
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        return {"v": MEDIA_INFO_VERSION, "unreadable": "ffprobe cannot read it as a recording"}
    try:
        found = json.loads(probe.stdout or "{}")
    except json.JSONDecodeError:
        return {"v": MEDIA_INFO_VERSION, "unreadable": "ffprobe cannot read it as a recording"}
    streams = found.get("streams", [])
    videos = [
        s for s in streams
        if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
    ]
    audio_streams = sum(1 for s in streams if s.get("codec_type") == "audio")
    raw_duration = found.get("format", {}).get("duration")
    try:
        duration_s = float(raw_duration) if raw_duration is not None else None
    except (TypeError, ValueError):
        duration_s = None
    if not videos:
        return _with_properties({
            "v": MEDIA_INFO_VERSION,
            "has_video": False,
            "width": None,
            "height": None,
            "duration_s": duration_s,
            "audio_streams": audio_streams,
        }, recording_properties(found))
    try:
        width, height = int(videos[0]["width"]), int(videos[0]["height"])
    except (KeyError, TypeError, ValueError):
        return {"v": MEDIA_INFO_VERSION, "unreadable": "ffprobe found a video stream with no dimensions"}
    return _with_properties({
        "v": MEDIA_INFO_VERSION,
        "has_video": True,
        "width": width,
        "height": height,
        "duration_s": duration_s,
        "audio_streams": audio_streams,
    }, recording_properties(found))


def _inspect_image(path: Path) -> dict[str, Any]:
    try:
        with Image.open(path) as image:
            width, height = image.size
            frames = int(getattr(image, "n_frames", 1) or 1)
            fmt = image.format
    except (UnidentifiedImageError, Image.DecompressionBombError, SyntaxError, ValueError, OSError) as error:
        reason = getattr(error, "strerror", None) or str(error) or "not a picture, or damaged"
        return {"v": MEDIA_INFO_VERSION, "unreadable": reason}
    return {
        "v": MEDIA_INFO_VERSION,
        "width": width,
        "height": height,
        "frames": frames,
        "format": fmt,
    }


def _inspect_pdf(path: Path) -> dict[str, Any]:
    try:
        doc = pymupdf.open(path)
    except pymupdf.FileDataError:
        return {"v": MEDIA_INFO_VERSION, "unreadable": "not a PDF, or damaged"}
    with doc:
        if doc.needs_pass:
            return {"v": MEDIA_INFO_VERSION, "unreadable": "password-protected"}
        try:
            seen: dict[int, tuple[int, int]] = {}
            for page in doc:
                for xref, _smask, width, height, *_ in page.get_images(full=True):
                    if xref not in seen:
                        seen[xref] = (min(int(width), int(height)), len(doc.xref_stream_raw(xref)))
        except (pymupdf.FileDataError, RuntimeError):
            return {"v": MEDIA_INFO_VERSION, "unreadable": "not a PDF, or damaged"}
        pictures = [[short_px, stored] for short_px, stored in seen.values()]
        return {
            "v": MEDIA_INFO_VERSION,
            "pages": doc.page_count,
            "image_count": len(pictures),
            "image_bytes": sum(stored for _, stored in pictures),
            "max_image_short_px": max((short_px for short_px, _ in pictures), default=0),
            "pictures": pictures,
        }


def _inspect_document(path: Path) -> dict[str, Any]:
    if path.suffix.lower() not in ZIP_DOCUMENT_TYPES:
        return {"v": MEDIA_INFO_VERSION}
    try:
        with zipfile.ZipFile(path) as archive:
            media_count = 0
            media_bytes = 0
            for info in archive.infolist():
                if info.is_dir():
                    continue
                lower = info.filename.lower()
                suffix = Path(lower).suffix
                if "/media/" in f"/{lower}" or lower.startswith("pictures/") or suffix in _EMBEDDED_MEDIA_TYPES:
                    if not lower.endswith("thumbnail.png") and not lower.endswith("thumbnail.jpeg"):
                        media_count += 1
                        media_bytes += info.compress_size
    except zipfile.BadZipFile:
        return {"v": MEDIA_INFO_VERSION, "unreadable": "not a valid zip document, or damaged"}
    return {
        "v": MEDIA_INFO_VERSION,
        "media_count": media_count,
        "media_bytes": media_bytes,
    }
