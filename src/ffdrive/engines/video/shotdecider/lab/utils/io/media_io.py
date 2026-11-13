"""Media probing, 16kHz PCM WAV extraction, and PyAV-free waveform loading."""

from __future__ import annotations

import json
import subprocess
import wave
from pathlib import Path

import numpy as np

from ffdrive.engines.video.shotdecider.lab.contracts.schemas import MediaMetadata, SubtitleTrackInfo
from ffdrive.engines.video.shotdecider.lab.utils.io.env_tools import compute_fast_file_hash, ensure_media_tools, make_workspace_key

# Bitmap subtitle codecs cannot be exported directly as UTF-8 SRT/VTT text
_BITMAP_SUB_CODECS = frozenset({"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"})


def _parse_fps(rate_str: str | None) -> float:
    if not rate_str or rate_str == "0/0":
        return 0.0
    if "/" in rate_str:
        num_s, den_s = rate_str.split("/", 1)
        num, den = float(num_s), float(den_s)
        return round(num / den, 4) if den > 0 else 0.0
    return round(float(rate_str), 4)


def probe_media(video_path: Path) -> MediaMetadata:
    """Inspect container streams via ffprobe and return immutable MediaMetadata."""
    resolved = video_path.resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Media file does not exist: {resolved}")

    _, ffprobe_bin = ensure_media_tools()
    proc = subprocess.run(
        [
            ffprobe_bin,
            "-v", "quiet",
            "-print_format", "json",
            "-show_format",
            "-show_streams",
            str(resolved),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    info = json.loads(proc.stdout or "{}")
    streams = info.get("streams", [])
    fmt = info.get("format", {})

    duration_s = float(fmt.get("duration") or 0.0)
    width = 0
    height = 0
    fps = 0.0
    has_video = False
    has_audio = False
    sub_tracks: list[SubtitleTrackInfo] = []

    for st in streams:
        codec_type = st.get("codec_type")
        codec_name = str(st.get("codec_name") or "").lower()
        if codec_type == "video" and not has_video and st.get("disposition", {}).get("attached_pic") != 1:
            has_video = True
            width = int(st.get("width") or 0)
            height = int(st.get("height") or 0)
            fps = _parse_fps(st.get("avg_frame_rate")) or _parse_fps(st.get("r_frame_rate"))
            if duration_s <= 0.0 and st.get("duration"):
                duration_s = float(st["duration"])
        elif codec_type == "audio":
            has_audio = True
            if duration_s <= 0.0 and st.get("duration"):
                duration_s = float(st["duration"])
        elif codec_type == "subtitle" and codec_name not in _BITMAP_SUB_CODECS:
            tags = st.get("tags") or {}
            sub_tracks.append(
                SubtitleTrackInfo(
                    stream_index=int(st.get("index", 0)),
                    codec_name=codec_name,
                    language=tags.get("language"),
                    title=tags.get("title"),
                )
            )

    fast_hash = compute_fast_file_hash(resolved)
    return MediaMetadata(
        file_path=str(resolved),
        file_size_bytes=resolved.stat().st_size,
        fast_hash=fast_hash,
        workspace_key=make_workspace_key(resolved, fast_hash),
        duration_s=round(duration_s, 3),
        width=width,
        height=height,
        fps=fps,
        has_video=has_video,
        has_audio=has_audio,
        subtitle_tracks=tuple(sub_tracks),
    )


def extract_wav16k(video_path: Path, out_wav_path: Path, *, overwrite: bool = False) -> Path:
    """Demux and resample audio track into 16kHz, mono, 16-bit PCM WAV."""
    if not overwrite and out_wav_path.exists() and out_wav_path.stat().st_size > 128:
        return out_wav_path

    ffmpeg_bin, _ = ensure_media_tools()
    out_wav_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_wav = out_wav_path.with_suffix(".tmp.wav")

    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-v", "error",
            "-i", str(video_path),
            "-vn",
            "-ac", "1",
            "-ar", "16000",
            "-f", "wav",
            "-c:a", "pcm_s16le",
            str(tmp_wav),
        ],
        check=True,
    )
    tmp_wav.replace(out_wav_path)
    return out_wav_path


def read_wav_float32(wav_path: Path) -> tuple[np.ndarray, int]:
    """Load 16-bit PCM WAV into normalized [-1.0, 1.0] float32 array and sample_rate."""
    with wave.open(str(wav_path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sample_rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())

    if sampwidth != 2:
        raise ValueError(f"Expected 16-bit PCM WAV, got sampwidth={sampwidth}: {wav_path}")

    pcm = np.frombuffer(raw, dtype=np.int16)
    if channels > 1:
        pcm = pcm.reshape(-1, channels).mean(axis=1).astype(np.int16)
    return pcm.astype(np.float32) / 32768.0, sample_rate