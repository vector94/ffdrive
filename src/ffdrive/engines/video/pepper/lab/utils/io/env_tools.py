"""System binary locator (FFmpeg/FFprobe on Windows) and O(1) large-file fingerprinting."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from pathlib import Path

_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+")


def ensure_media_tools() -> tuple[str, str]:
    """Locate `ffmpeg` and `ffprobe`, auto-mounting WinGet/standard Windows paths if needed."""
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if ffmpeg and ffprobe:
        return ffmpeg, ffprobe

    if os.name == "nt":
        candidates: list[Path] = [
            Path(r"C:\Program Files\ffmpeg\bin"),
            Path(r"C:\ffmpeg\bin"),
        ]
        winget_dir = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
        if winget_dir.exists():
            for exe in winget_dir.rglob("ffmpeg.exe"):
                candidates.append(exe.parent)

        for folder in candidates:
            if (folder / "ffmpeg.exe").exists() and (folder / "ffprobe.exe").exists():
                os.environ["PATH"] = str(folder) + os.pathsep + os.environ.get("PATH", "")
                break

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise RuntimeError(
            "FFmpeg / FFprobe not found on PATH. Install via `winget install Gyan.FFmpeg`."
        )
    return ffmpeg, ffprobe


def compute_fast_file_hash(file_path: Path, *, chunk_bytes: int = 1024 * 1024) -> str:
    """Compute a deterministic 16-hex-char SHA256 fingerprint in <2ms by sampling head/mid/tail."""
    size = file_path.stat().st_size
    hasher = hashlib.sha256()
    hasher.update(str(size).encode("ascii"))

    with file_path.open("rb") as f:
        if size <= chunk_bytes * 3:
            hasher.update(f.read())
        else:
            hasher.update(f.read(chunk_bytes))
            f.seek(size // 2 - chunk_bytes // 2)
            hasher.update(f.read(chunk_bytes))
            f.seek(max(0, size - chunk_bytes))
            hasher.update(f.read(chunk_bytes))

    return hasher.hexdigest()[:16]


def make_workspace_key(file_path: Path, fast_hash: str | None = None) -> str:
    """Build a human-readable, filesystem-safe key `<stem>_<hash10>` for cache/audio files."""
    digest = (fast_hash or compute_fast_file_hash(file_path))[:10]
    clean_stem = _SAFE_STEM_RE.sub("_", file_path.stem).strip("_")[:32] or "media"
    return f"{clean_stem}_{digest}"