"""Pure domain algorithms for Whisper anti-hallucination, prosodic segmentation,
STFT acoustic state-machine analysis, and bilingual token indexing.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import numpy as np

from ffdrive.engines.video.shotdecider.lab.contracts.schemas import (
    AcousticSpan,
    AcousticState,
    AudioEvidence,
    AudioSourceKind,
    AudioStats,
    DeicticCue,
    RawSubtitleCue,
    RawWhisperResult,
    RawWhisperSegment,
    RawWordToken,
    Utterance,
)

# Bilingual tokenization patterns
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[.%x+-][a-z0-9%]+)*", re.IGNORECASE)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_NUMBER_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?%?")
_SENTENCE_END_CHARS = frozenset(".?!。？！；;")

# Common Whisper Large-v3 BGM / silence hallucination phrases
_HALLUCINATION_PHRASES = (
    "thank you for watching",
    "thanks for watching",
    "please subscribe",
    "like and subscribe",
    "subtitles by",
    "amara.org",
    "请不吝点赞",
    "订阅转发",
    "打赏支持",
    "明镜与点点",
    "感谢观看",
    "谢谢观看",
    "字幕由",
    "优优独播剧场",
)

# Bilingual visual pointer / slide-reference cues
_DEICTIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (label, re.compile(pat, re.IGNORECASE))
    for label, pat in (
        ("look at", r"\b(?:look at|take a look at|looking at)\s+(?:this|the|these)\b"),
        ("on slide/chart", r"\b(?:on this|in this)\s+(?:slide|chart|diagram|graph|table|architecture)\b"),
        ("as shown", r"\b(?:as shown|as you can see|here you can see|shown here)\b"),
        ("key specs/summary", r"\b(?:key specs|specifications|architecture|benchmark|in summary|to summarize)\b"),
        ("看图/看表", r"(?:看一?下?|大家看|请看)(?:这张|这页|屏幕|上面|下面|左边|右边)?(?:图|表|PPT|幻灯片|数据|参数|架构)"),
        ("如图所示", r"(?:如图|如表|画面中|屏幕上)(?:所示|显示|可以看到)"),
        ("核心参数/架构", r"(?:核心参数|关键指标|性能对比|系统架构|架构图|总结一下|做个总结)"),
    )
)


# ============================================================================
# 1. Bilingual Tokenization & Numeric Conflict Lock
# ============================================================================

def tokenize_bilingual(text: str) -> list[str]:
    """Tokenize mixed English/Chinese/numeric text into normalized lexical units."""
    lowered = text.lower()
    tokens: list[str] = [m.group(0) for m in _ASCII_TOKEN_RE.finditer(lowered)]
    for run in _CJK_RUN_RE.findall(lowered):
        if len(run) == 1:
            tokens.append(run)
        else:
            # Emit overlapping CJK bigrams so terms like "核心参数" -> ["核心", "心参", "参数"] match reliably
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


def numbers_conflict(text_a: str, text_b: str) -> bool:
    """Return True if both texts contain numbers and their numeric sets disagree (e.g. 120 vs 150)."""
    nums_a = set(_NUMBER_TOKEN_RE.findall(text_a))
    nums_b = set(_NUMBER_TOKEN_RE.findall(text_b))
    return bool(nums_a and nums_b and nums_a != nums_b)


def query_tokens_in_window(
    utterances: Sequence[Utterance],
    center_s: float,
    *,
    window_s: float = 4.0,
) -> set[str]:
    """Collect all bilingual tokens spoken within `[center_s - window_s, center_s + window_s]`."""
    lo, hi = center_s - window_s, center_s + window_s
    collected: set[str] = set()
    for utt in utterances:
        if utt.end_s < lo or utt.start_s > hi:
            continue
        if utt.words:
            sub_words = [w.word for w in utt.words if w.end_s >= lo and w.start_s <= hi]
            collected.update(tokenize_bilingual(" ".join(sub_words)))
        else:
            collected.update(tokenize_bilingual(utt.text))
    return collected


# ============================================================================
# 2. Whisper Triple Anti-Hallucination & Prosodic Utterance Builder
# ============================================================================

def _is_hallucination_text(text: str) -> bool:
    norm = re.sub(r"\s+", " ", text.strip().lower())
    if not norm:
        return True
    if len(norm) <= 45 and any(p in norm for p in _HALLUCINATION_PHRASES):
        return True
    # Detect pathological single-character or short-phrase stuttering inside one segment
    if len(norm) >= 20 and len(set(norm)) <= 3:
        return True
    return False


def clean_whisper_segments(raw: RawWhisperResult) -> list[RawWhisperSegment]:
    """Filter out BGM/silence hallucinations, high compression loops, and consecutive duplicates."""
    kept: list[RawWhisperSegment] = []
    prev_norm = ""

    for seg in raw.segments:
        if seg.end_s <= seg.start_s:
            continue
        if seg.no_speech_prob > 0.65 and seg.avg_logprob < -0.35:
            continue
        if seg.compression_ratio > 2.4:
            continue
        if seg.no_speech_prob > 0.45 and seg.avg_logprob < -1.15:
            continue
        if _is_hallucination_text(seg.text):
            continue

        norm = re.sub(r"[\s,.?!。，？！]+", "", seg.text.lower())
        if not norm:
            continue
        # Collapse exact back-to-back BGM repetition loops
        if norm == prev_norm and len(norm) <= 24:
            continue

        kept.append(seg)
        prev_norm = norm

    return kept


def build_utterances_from_whisper(
    segments: Sequence[RawWhisperSegment],
    *,
    pause_split_s: float = 0.42,
    prosodic_pause_min_s: float = 0.35,
    max_utterance_s: float = 14.0,
) -> tuple[tuple[Utterance, ...], tuple[float, ...]]:
    """Regroup word tokens into natural semantic utterances and extract prosodic pause timestamps."""
    all_words: list[RawWordToken] = []
    fallback_utts: list[Utterance] = []

    for seg in segments:
        if seg.words:
            all_words.extend(seg.words)
        else:
            fallback_utts.append(
                Utterance(
                    id=len(fallback_utts) + 1,
                    start_s=seg.start_s,
                    end_s=seg.end_s,
                    text=seg.text.strip(),
                    words=(),
                    low_confidence=seg.avg_logprob < -0.85,
                )
            )

    if not all_words:
        pauses = tuple(
            round(u1.end_s, 3)
            for u1, u2 in zip(fallback_utts, fallback_utts[1:])
            if u2.start_s - u1.end_s >= prosodic_pause_min_s
        )
        return tuple(fallback_utts), pauses

    utterances: list[Utterance] = []
    pauses_list: list[float] = []
    buf: list[RawWordToken] = []

    def flush_buffer() -> None:
        if not buf:
            return
        raw_text = "".join(w.word for w in buf).strip()
        if raw_text:
            mean_prob = sum(w.probability for w in buf) / len(buf)
            utterances.append(
                Utterance(
                    id=len(utterances) + 1,
                    start_s=buf[0].start_s,
                    end_s=buf[-1].end_s,
                    text=raw_text,
                    words=tuple(buf),
                    low_confidence=mean_prob < 0.55,
                )
            )
        buf.clear()

    for idx, tok in enumerate(all_words):
        buf.append(tok)
        nxt = all_words[idx + 1] if idx + 1 < len(all_words) else None
        gap_after = (nxt.start_s - tok.end_s) if nxt is not None else 999.0
        span_s = tok.end_s - buf[0].start_s
        ends_punct = bool(tok.word.rstrip()) and tok.word.rstrip()[-1] in _SENTENCE_END_CHARS

        if gap_after >= prosodic_pause_min_s and nxt is not None:
            pauses_list.append(round(tok.end_s, 3))

        if nxt is None or gap_after >= pause_split_s or ends_punct or span_s >= max_utterance_s:
            flush_buffer()

    return tuple(utterances), tuple(dict.fromkeys(pauses_list))


# ============================================================================
# 3. Subtitle Rolling-Overlap Cleaner & Converter
# ============================================================================

def _strip_rolling_overlap(prev_text: str, curr_text: str) -> str:
    """Remove duplicated prefix when auto-generated YouTube/VTT subtitles roll line-by-line."""
    if not prev_text or not curr_text:
        return curr_text
    if curr_text == prev_text:
        return ""
    if curr_text.startswith(prev_text):
        return curr_text[len(prev_text) :].strip()
    max_k = min(len(prev_text), len(curr_text))
    for k in range(max_k, 5, -1):
        if prev_text.endswith(curr_text[:k]):
            return curr_text[k:].strip()
    return curr_text


def build_utterances_from_subtitles(
    cues: Sequence[RawSubtitleCue],
    *,
    prosodic_pause_min_s: float = 0.35,
) -> tuple[tuple[Utterance, ...], tuple[float, ...], str]:
    """Convert raw subtitle cues into deduplicated Utterances, pauses, and inferred language."""
    utterances: list[Utterance] = []
    prev_raw = ""

    for cue in cues:
        novel = _strip_rolling_overlap(prev_raw, cue.text)
        prev_raw = cue.text
        if not novel:
            continue
        utterances.append(
            Utterance(
                id=len(utterances) + 1,
                start_s=cue.start_s,
                end_s=cue.end_s,
                text=novel,
                words=(),
                low_confidence=False,
            )
        )

    pauses = tuple(
        round(u1.end_s, 3)
        for u1, u2 in zip(utterances, utterances[1:])
        if u2.start_s - u1.end_s >= prosodic_pause_min_s
    )

    joined = " ".join(u.text for u in utterances[:50])
    cjk_chars = sum(len(m) for m in _CJK_RUN_RE.findall(joined))
    ascii_words = len(_ASCII_TOKEN_RE.findall(joined))
    if cjk_chars > 0 and cjk_chars >= ascii_words:
        lang = "zh"
    elif ascii_words > 0:
        lang = "en"
    else:
        lang = "unknown"

    return tuple(utterances), pauses, lang


# ============================================================================
# 4. Vectorized Pure-Waveform Acoustic State Machine (STFT)
# ============================================================================

def analyze_acoustic_timeline(
    waveform: np.ndarray,
    sample_rate: int,
    utterances: Sequence[Utterance],
    *,
    duration_s: float,
    hop_s: float = 0.25,
) -> tuple[AcousticSpan, ...]:
    """Classify every 0.25s window into CLEAN_SPEECH, BGM_SPEECH, PURE_BGM_OR_APPLAUSE, or SILENCE."""
    total_dur = max(duration_s, round(waveform.size / max(sample_rate, 1), 3))
    if total_dur <= 0.0:
        return ()
    if waveform.size == 0:
        return (AcousticSpan(AcousticState.SILENCE, 0.0, total_dur, -96.0, 0.0),)

    hop_samples = max(1, round(sample_rate * hop_s))
    n_hops = max(1, int(np.ceil(waveform.size / hop_samples)))
    pad_len = n_hops * hop_samples - waveform.size
    padded = np.pad(waveform, (0, pad_len), mode="constant") if pad_len > 0 else waveform
    frames = padded.reshape(n_hops, hop_samples)

    # Remove DC offset per frame before RMS & FFT
    frames_zero_mean = frames - frames.mean(axis=1, keepdims=True)
    rms = np.sqrt(np.mean(frames_zero_mean**2, axis=1))
    dbfs = 20.0 * np.log10(np.maximum(rms, 1e-5))

    # Vectorized Hann-windowed rFFT for vocal band (300-3400 Hz) vs broadband (60-7800 Hz)
    window = np.hanning(hop_samples).astype(np.float32)
    spec_power = np.abs(np.fft.rfft(frames_zero_mean * window, axis=1)) ** 2
    freqs = np.fft.rfftfreq(hop_samples, d=1.0 / sample_rate)

    broad_mask = (freqs >= 60.0) & (freqs <= min(7800.0, sample_rate * 0.49))
    vocal_mask = (freqs >= 300.0) & (freqs <= 3400.0)
    broad_energy = np.maximum(spec_power[:, broad_mask].sum(axis=1), 1e-12)
    vocal_ratio = spec_power[:, vocal_mask].sum(axis=1) / broad_energy

    # Adaptive silence threshold anchored between -48 dBFS and -31 dBFS
    p15 = float(np.percentile(dbfs, 15))
    p90 = float(np.percentile(dbfs, 90))
    if p90 < -46.0:
        silence_thresh = -30.0  # Practically dead-silent audio track
    else:
        silence_thresh = float(np.clip(p15 + 6.5, -46.0, -31.0))

    # Mark speech activity per hop
    speech_hops = np.zeros(n_hops, dtype=bool)
    for utt in utterances:
        i0 = max(0, int(np.floor(utt.start_s / hop_s)))
        i1 = min(n_hops, int(np.ceil(utt.end_s / hop_s)))
        if i1 > i0:
            speech_hops[i0:i1] = True

    # Classify each hop: 0=SILENCE, 1=CLEAN_SPEECH, 2=BGM_SPEECH, 3=PURE_BGM_OR_APPLAUSE
    non_speech_loud = (~speech_hops) & (dbfs >= silence_thresh + 2.5)
    global_bgm_bed = float(non_speech_loud.mean()) >= 0.30

    codes = np.zeros(n_hops, dtype=np.int8)
    for i in range(n_hops):
        if speech_hops[i]:
            has_heavy_accompaniment = (vocal_ratio[i] < 0.50) or (
                global_bgm_bed and vocal_ratio[i] < 0.62 and dbfs[i] >= silence_thresh + 4.0
            )
            codes[i] = 2 if has_heavy_accompaniment else 1
        elif dbfs[i] >= silence_thresh + 2.0:
            codes[i] = 3
        else:
            codes[i] = 0

    # Smooth isolated single-hop (0.25s) state flickers
    if n_hops >= 3:
        smoothed = codes.copy()
        for i in range(1, n_hops - 1):
            if codes[i - 1] == codes[i + 1] and codes[i] != codes[i - 1]:
                smoothed[i] = codes[i - 1]
        codes = smoothed

    code_to_state = {
        0: AcousticState.SILENCE,
        1: AcousticState.CLEAN_SPEECH,
        2: AcousticState.BGM_SPEECH,
        3: AcousticState.PURE_BGM_OR_APPLAUSE,
    }

    spans: list[AcousticSpan] = []
    seg_start = 0
    for i in range(1, n_hops + 1):
        if i == n_hops or codes[i] != codes[seg_start]:
            t0 = round(seg_start * hop_s, 3)
            t1 = round(min(total_dur, i * hop_s), 3) if i < n_hops else round(total_dur, 3)
            if t1 > t0:
                spans.append(
                    AcousticSpan(
                        state=code_to_state[int(codes[seg_start])],
                        start_s=t0,
                        end_s=t1,
                        mean_rms_dbfs=round(float(dbfs[seg_start:i].mean()), 2),
                        vocal_band_ratio=round(float(vocal_ratio[seg_start:i].mean()), 4),
                    )
                )
            seg_start = i

    return tuple(spans)


# ============================================================================
# 5. Deictic Visual-Pointer Extraction & Final Evidence Packaging
# ============================================================================

def extract_deictic_cues(utterances: Sequence[Utterance]) -> tuple[DeicticCue, ...]:
    """Locate spoken visual pointers ('look at this chart', '看这张图', etc.) with exact timestamps."""
    cues: list[DeicticCue] = []
    for utt in utterances:
        for label, pattern in _DEICTIC_PATTERNS:
            match = pattern.search(utt.text)
            if not match:
                continue
            # Estimate intra-utterance timestamp proportionally or via word tokens
            ratio = match.start() / max(1, len(utt.text))
            est_time = round(utt.start_s + ratio * (utt.end_s - utt.start_s), 3)
            cues.append(
                DeicticCue(
                    time_s=est_time,
                    utterance_id=utt.id,
                    matched_phrase=label,
                    snippet=utt.text[:80],
                )
            )
            break
    return tuple(cues)


def assemble_audio_evidence(
    *,
    video_hash: str,
    workspace_key: str,
    source_kind: AudioSourceKind,
    language: str,
    duration_s: float,
    utterances: tuple[Utterance, ...],
    prosodic_pauses_s: tuple[float, ...],
    acoustic_spans: tuple[AcousticSpan, ...],
) -> AudioEvidence:
    """Compute global acoustic/speech statistics and package an immutable AudioEvidence."""
    deictic_cues = extract_deictic_cues(utterances)
    safe_dur = max(duration_s, 0.001)

    clean_dur = sum(s.end_s - s.start_s for s in acoustic_spans if s.state is AcousticState.CLEAN_SPEECH)
    bgm_sp_dur = sum(s.end_s - s.start_s for s in acoustic_spans if s.state is AcousticState.BGM_SPEECH)
    bgm_only_dur = sum(
        s.end_s - s.start_s for s in acoustic_spans if s.state is AcousticState.PURE_BGM_OR_APPLAUSE
    )
    sil_dur = sum(s.end_s - s.start_s for s in acoustic_spans if s.state is AcousticState.SILENCE)

    total_tokens = sum(len(tokenize_bilingual(u.text)) for u in utterances)
    tpm = round(total_tokens / (safe_dur / 60.0), 1) if duration_s > 0 else 0.0

    stats = AudioStats(
        speech_coverage=round(min(1.0, (clean_dur + bgm_sp_dur) / safe_dur), 4),
        bgm_speech_coverage=round(min(1.0, bgm_sp_dur / safe_dur), 4),
        bgm_only_coverage=round(min(1.0, bgm_only_dur / safe_dur), 4),
        silence_coverage=round(min(1.0, sil_dur / safe_dur), 4),
        tokens_per_minute=tpm,
        total_utterances=len(utterances),
        pause_count=len(prosodic_pauses_s),
        deictic_cue_count=len(deictic_cues),
    )

    return AudioEvidence(
        video_hash=video_hash,
        workspace_key=workspace_key,
        source_kind=source_kind,
        language=language,
        duration_s=duration_s,
        utterances=utterances,
        prosodic_pauses_s=prosodic_pauses_s,
        deictic_cues=deictic_cues,
        acoustic_spans=acoustic_spans,
        stats=stats,
    )