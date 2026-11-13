"""Orchestrates media probing, the transcript ffdrive gives, acoustic analysis, and caching.

In ffdrive, what was said comes from ffdrive's own speech step (subtitles first, then speech to text), handed in as
`transcript`: the original's subtitle and Whisper tiers are gone. The sound itself is still measured here."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np

from ffdrive.engines.video.shotdecider.lab.contracts.config import AIRuntimeConfig, AssetPaths
from ffdrive.engines.video.shotdecider.lab.contracts.schemas import (
    AudioEvidence,
    AudioSourceKind,
    MediaMetadata,
    RawSubtitleCue,
)
from ffdrive.engines.video.shotdecider.lab.core.audio_algos import (
    analyze_acoustic_timeline,
    assemble_audio_evidence,
    build_utterances_from_subtitles,
)
from ffdrive.engines.video.shotdecider.lab.utils.io import (
    extract_wav16k,
    probe_media,
    read_wav_float32,
)
from ffdrive.engines.video.shotdecider.lab.workers.cache_manager import CacheManager

AUDIO_CACHE_FILE = "01_audio_evidence.json"


def extract_audio_evidence(
    video_path: Path,
    *,
    paths: AssetPaths | None = None,
    runtime: AIRuntimeConfig | None = None,
    prefer_subtitles: bool = True,
    force_recompute: bool = False,
    language: str | None = None,
    transcript: Sequence[RawSubtitleCue] = (),
) -> tuple[MediaMetadata, AudioEvidence]:
    """Run (or load cached) complete audio & acoustic intelligence extraction for `video_path`.

    `transcript` is what ffdrive found was said, in time order; `prefer_subtitles` is the original's and unused."""
    cfg_paths = paths or AssetPaths()
    cfg_runtime = runtime or AIRuntimeConfig()
    cache = CacheManager(cfg_paths.cache_dir)

    meta = probe_media(video_path)

    if not force_recompute:
        cached = cache.load(meta.workspace_key, AUDIO_CACHE_FILE, AudioEvidence)
        if cached is not None and cached.video_hash == meta.fast_hash:
            return meta, cached

    # Extract 16kHz mono waveform when audio stream exists
    waveform = np.empty(0, dtype=np.float32)
    sample_rate = 16000
    wav_path = cfg_paths.audios_dir / f"{meta.workspace_key}.wav"
    if meta.has_audio:
        extract_wav16k(Path(meta.file_path), wav_path, overwrite=force_recompute)
        waveform, sample_rate = read_wav_float32(wav_path)

    utterances = ()
    pauses = ()
    detected_lang = language or "unknown"
    source_kind: AudioSourceKind = "no_audio"

    # What was said: ffdrive's transcript, built like subtitle cues (sentences, without word timings)
    if transcript:
        utterances, pauses, said_lang = build_utterances_from_subtitles(list(transcript))
        detected_lang = language or said_lang
        source_kind = "ffdrive_transcript"

    acoustic_spans = analyze_acoustic_timeline(
        waveform,
        sample_rate,
        utterances,
        duration_s=meta.duration_s,
    )

    evidence = assemble_audio_evidence(
        video_hash=meta.fast_hash,
        workspace_key=meta.workspace_key,
        source_kind=source_kind,
        language=detected_lang,
        duration_s=meta.duration_s,
        utterances=utterances,
        prosodic_pauses_s=pauses,
        acoustic_spans=acoustic_spans,
    )

    cache.save(meta.workspace_key, AUDIO_CACHE_FILE, evidence, AudioEvidence)
    return meta, evidence