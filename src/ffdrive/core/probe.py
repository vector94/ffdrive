"""Step 1: read a recording's details and take out its sound.

Nothing here changes the recording: ffprobe and ffmpeg only read it.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

SAMPLE_RATE = 16_000  # what speech-to-text engines expect


@dataclass(frozen=True)
class MediaInfo:
    path: Path
    duration_s: float
    size_bytes: int
    has_video: bool
    has_audio: bool
    subtitle_streams: int
    sha256: str


class UnreadableMediaError(Exception):
    def __init__(self, path: Path, reason: str):
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


def probe_media(path: Path) -> MediaInfo:
    """Read a recording's length, streams and fingerprint, or raise UnreadableMediaError."""
    path = Path(path)
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise UnreadableMediaError(path, result.stderr.strip() or "ffprobe could not read it")
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams", [])
    if not streams:
        raise UnreadableMediaError(path, "no sound or picture streams")
    kinds = [s.get("codec_type") for s in streams]
    attached_pictures = sum(1 for s in streams if s.get("disposition", {}).get("attached_pic"))
    return MediaInfo(
        path=path,
        duration_s=float(data.get("format", {}).get("duration") or 0.0),
        size_bytes=path.stat().st_size,
        has_video=kinds.count("video") - attached_pictures > 0,
        has_audio="audio" in kinds,
        subtitle_streams=kinds.count("subtitle"),
        sha256=sha256_of(path),
    )


def extract_audio(path: Path, out_wav: Path) -> Path:
    """Save the main sound track as a one-channel, 16 kHz, 16-bit WAV file."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    _ffmpeg("-i", path, "-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", out_wav)
    return out_wav


def extract_subtitles(path: Path, out_srt: Path) -> Path | None:
    """Save the first subtitle track as an SRT file, or return None when there is none."""
    if probe_media(path).subtitle_streams == 0:
        return None
    out_srt.parent.mkdir(parents=True, exist_ok=True)
    _ffmpeg("-i", path, "-map", "0:s:0", out_srt)
    return out_srt


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _ffmpeg(*args: object) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *map(str, args)], check=True)


@dataclass(frozen=True)
class VideoSize:
    width: int
    height: int
    duration_s: float
    audio_streams: int


def video_size(path: Path) -> VideoSize | None:
    """A recording's picture width and height, length and number of sound streams; None when it has only sound.
    Raises UnreadableMediaError."""
    found = _streams(path)
    pictures = [s for s in found["streams"] if s.get("codec_type") == "video"
                and not s.get("disposition", {}).get("attached_pic")]
    if not pictures:
        return None
    audio = sum(1 for s in found["streams"] if s.get("codec_type") == "audio")
    return VideoSize(int(pictures[0]["width"]), int(pictures[0]["height"]), float(found["format"]["duration"]), audio)


def _streams(path: Path) -> dict:
    result = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise UnreadableMediaError(path, "ffprobe cannot read it as a recording")
    return json.loads(result.stdout)
