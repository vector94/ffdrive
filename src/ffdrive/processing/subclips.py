"""Detecting when a shorter recording is a sub-clip taken from a longer recording, and checking all 4 safety gates
before clean-up may remove the shorter clip.

1. Multimodal alignment (no OpenCV required):
   - 8 kHz mono STFT peak-pair constellation hashes locate the exact time offset δ = t_parent - t_child, surviving
     re-encoding, sample-rate/channel conversion (e.g. 16 kHz mono Teams -> 44.1 kHz stereo Clipchamp) and volume shifts.
   - 0.5 fps perceptual frame hashes confirm visual alignment and cover silent screen recordings.
2. Four mandatory safety gates before clean-up proposes deleting a sub-clip:
   - Gate 1 (Full temporal containment): >= 95% rolling-window coverage, <= 1.5 s boundary overhang, and <= 3.0 s
     longest contiguous unmatched active segment (blocks clips with custom intros, outros or spliced edits).
   - Gate 2 (Stream & resolution parity): parent keeps sound when child has sound, and parent video height >= 85% of
     child video height (blocks replacing a sharp 1080p clip with a blurry 360p recording).
   - Gate 3 (Parent extraction completeness): parent recording has a checked package, spans covering [offset_s, end_s],
     and extracted transcript covering voiced stretches (promoting any cleaner slide reading if child was processed too).
   - Gate 4 (Reversible clean-up + timestamped pointer): carried out into the bin with a #t=<offset_s> pointer.
"""

from __future__ import annotations

import json
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import imagehash
import numpy as np
from PIL import Image

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.kinds import content_kind
from ffdrive.core.models import FileRow, ScreenKind
from ffdrive.core.probe import UnreadableMediaError, probe_media
from ffdrive.core.words import same_words, words_of
from ffdrive.storage.duplicates import _keep_rank
from ffdrive.storage.inventory import Inventory

AUDIO_SR = 8000
N_FFT = 512
HOP = 256  # 32 ms per STFT frame (31.25 frames/s)
FRAME_S = HOP / AUDIO_SR
TILE_FRAMES = 6  # ~0.192 s per constellation tile
PEAKS_PER_TILE = 4
FAN_OUT = 5
MIN_DT_FRAMES = 4   # ~0.13 s
MAX_DT_FRAMES = 64  # ~2.05 s
BANDS: tuple[tuple[int, int], ...] = (
    (1, 11), (11, 23), (23, 41), (41, 67), (67, 103), (103, 147), (147, 197), (197, 249),
)

VISUAL_STEP_S = 2.0
VISUAL_SIZE = 64
NOKEY_ABOVE_S = 180.0
PHASH_MATCH_BITS = 12

MIN_SUBCLIP_S = 8.0
MIN_LONGER_BY_S = 3.0
MAX_OVERHANG_S = 1.5
MIN_MATCHED_SHARE = 0.95
MAX_UNMATCHED_ACTIVE_S = 3.0
MIN_RESOLUTION_RATIO = 0.85


@dataclass(frozen=True)
class RecordingSignature:
    content_id: int
    duration_s: float
    width: int | None
    height: int | None
    has_audio: bool
    has_video: bool
    audio_hashes: np.ndarray  # shape (N, 2), dtype uint32: (hash, frame_idx)
    audio_voiced: np.ndarray  # shape (S,), dtype uint8: 0 or 1 per second
    visual_hashes: np.ndarray  # shape (M,), dtype uint64: 1 pHash per VISUAL_STEP_S


@dataclass(frozen=True)
class SubclipRecord:
    child_content_id: int
    parent_content_id: int
    child_file: FileRow
    parent_file: FileRow
    child_duration_s: float
    parent_duration_s: float
    offset_s: float
    end_s: float
    matched_share: float
    audio_coverage: float
    visual_coverage: float
    max_unmatched_s: float
    quality_ok: bool
    extraction_verified: bool
    block_reason: str | None

    @property
    def ready_to_clean(self) -> bool:
        return self.quality_ok and self.extraction_verified and self.block_reason is None


# --- signal extraction ------------------------------------------------------------------------------------------------

def _probe_video_dimensions(path: Path) -> tuple[int | None, int | None]:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height,disposition", "-of", "json", str(path)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None, None
    data = json.loads(result.stdout or "{}")
    for stream in data.get("streams", []):
        if not stream.get("disposition", {}).get("attached_pic"):
            w, h = stream.get("width"), stream.get("height")
            if w and h:
                return int(w), int(h)
    return None, None


def compute_signature(path: Path, content_id: int = 0) -> RecordingSignature:
    """Compute compact audio constellation and 0.5 fps visual pHash signatures for a recording."""
    info = probe_media(path)
    width, height = _probe_video_dimensions(path) if info.has_video else (None, None)
    if info.has_audio and info.duration_s > 0.5:
        audio_hashes, audio_voiced = _audio_constellation(path)
    else:
        audio_hashes = np.zeros((0, 2), dtype=np.uint32)
        audio_voiced = np.zeros(max(1, int(np.ceil(info.duration_s))), dtype=np.uint8)
    if info.has_video and info.duration_s > 0.5:
        visual_hashes = _visual_phashes(path, info.duration_s)
    else:
        visual_hashes = np.zeros(0, dtype=np.uint64)
    return RecordingSignature(
        content_id=content_id,
        duration_s=float(info.duration_s),
        width=width,
        height=height,
        has_audio=info.has_audio,
        has_video=info.has_video,
        audio_hashes=audio_hashes,
        audio_voiced=audio_voiced,
        visual_hashes=visual_hashes,
    )


def _audio_constellation(path: Path) -> tuple[np.ndarray, np.ndarray]:
    res = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(AUDIO_SR), "-f", "s16le", "-"],
        capture_output=True,
    )
    if res.returncode != 0 or len(res.stdout) < N_FFT * 2:
        return np.zeros((0, 2), dtype=np.uint32), np.zeros(0, dtype=np.uint8)
    samples = np.frombuffer(res.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    n_secs = max(1, int(np.ceil(samples.size / AUDIO_SR)))
    padded_sec = np.pad(samples, (0, n_secs * AUDIO_SR - samples.size))
    sec_rms = np.sqrt(np.mean(padded_sec.reshape(n_secs, AUDIO_SR) ** 2, axis=1))
    p95_rms = float(np.percentile(sec_rms, 95)) if sec_rms.size else 0.0
    voiced = ((sec_rms >= max(8e-4, 0.04 * p95_rms)) & (p95_rms >= 8e-4)).astype(np.uint8)

    scale = float(np.percentile(np.abs(samples), 99))
    if scale < 5e-4:
        return np.zeros((0, 2), dtype=np.uint32), voiced
    samples = samples / scale

    window = np.hanning(N_FFT).astype(np.float32)
    chunk_samples = 300 * AUDIO_SR
    peaks: list[tuple[int, int]] = []
    frame_offset = 0
    pos = 0
    while pos + N_FFT <= samples.size:
        end = min(samples.size, pos + chunk_samples + (N_FFT - HOP))
        chunk = samples[pos:end]
        n_frames = 1 + (chunk.size - N_FFT) // HOP
        strides = (chunk.strides[0] * HOP, chunk.strides[0])
        frames = np.lib.stride_tricks.as_strided(chunk, shape=(n_frames, N_FFT), strides=strides)
        spec = np.log1p(10.0 * np.abs(np.fft.rfft(frames * window, axis=1))).astype(np.float32)
        peaks.extend(_tile_peaks(spec, frame_offset))
        frame_offset += n_frames
        pos += n_frames * HOP

    if len(peaks) < 2:
        return np.zeros((0, 2), dtype=np.uint32), voiced

    peaks.sort()
    pairs: list[tuple[int, int]] = []
    n_peaks = len(peaks)
    for i in range(n_peaks):
        t1, f1 = peaks[i]
        f1_q = (f1 // 2) & 0x7F
        added = 0
        for j in range(i + 1, n_peaks):
            dt = peaks[j][0] - t1
            if dt < MIN_DT_FRAMES:
                continue
            if dt > MAX_DT_FRAMES:
                break
            f2_q = (peaks[j][1] // 2) & 0x7F
            h = (f1_q << 14) | (f2_q << 7) | (dt & 0x7F)
            pairs.append((h, t1))
            added += 1
            if added >= FAN_OUT:
                break
    return np.array(pairs, dtype=np.uint32) if pairs else np.zeros((0, 2), dtype=np.uint32), voiced


def _tile_peaks(spec: np.ndarray, frame_offset: int) -> list[tuple[int, int]]:
    n_frames = spec.shape[0]
    n_tiles = n_frames // TILE_FRAMES
    if n_tiles == 0:
        return []
    trimmed = spec[: n_tiles * TILE_FRAMES]
    band_medians = [float(np.median(trimmed[:, b0:b1])) for b0, b1 in BANDS]
    out: list[tuple[int, int]] = []
    for t_idx in range(n_tiles):
        t0 = t_idx * TILE_FRAMES
        tile = trimmed[t0 : t0 + TILE_FRAMES]
        candidates: list[tuple[float, int, int]] = []
        for (b0, b1), med in zip(BANDS, band_medians):
            sub = tile[:, b0:b1]
            flat_idx = int(np.argmax(sub))
            val = float(sub.flat[flat_idx])
            if val >= max(0.35, med + 0.25):
                dt_local, df_local = divmod(flat_idx, b1 - b0)
                candidates.append((val, frame_offset + t0 + dt_local, b0 + df_local))
        candidates.sort(reverse=True)
        for _, tf, fb in candidates[:PEAKS_PER_TILE]:
            out.append((tf, fb))
    return out


def _visual_phashes(path: Path, duration_s: float) -> np.ndarray:
    cmd = ["ffmpeg", "-nostdin", "-v", "error"]
    if duration_s >= NOKEY_ABOVE_S:
        cmd += ["-skip_frame", "nokey"]
    cmd += [
        "-i", str(path),
        "-an",
        "-vf", f"fps={1.0 / VISUAL_STEP_S},scale={VISUAL_SIZE}:{VISUAL_SIZE}",
        "-f", "rawvideo",
        "-pix_fmt", "gray",
        "-",
    ]
    res = subprocess.run(cmd, capture_output=True)
    frame_bytes = VISUAL_SIZE * VISUAL_SIZE
    if res.returncode != 0 or len(res.stdout) < frame_bytes:
        return np.zeros(0, dtype=np.uint64)
    n_frames = len(res.stdout) // frame_bytes
    raw = np.frombuffer(res.stdout[: n_frames * frame_bytes], dtype=np.uint8).reshape(n_frames, VISUAL_SIZE, VISUAL_SIZE)
    hashes = np.empty(n_frames, dtype=np.uint64)
    for i in range(n_frames):
        hashes[i] = int(str(imagehash.phash(Image.fromarray(raw[i], mode="L"))), 16)
    return hashes


# --- database persistence ---------------------------------------------------------------------------------------------

def ensure_signatures(catalogue: Catalogue, files_by_content: dict[int, FileRow]) -> dict[int, RecordingSignature]:
    """Load or compute signatures for the given active recording contents."""
    if not files_by_content:
        return {}
    ids = list(files_by_content)
    rows = catalogue.connection.execute(
        "SELECT content_id, duration_s, width, height, has_audio, has_video, audio_hashes, audio_voiced, visual_hashes "
        "FROM recording_signatures WHERE content_id = ANY(%s)",
        (ids,),
    ).fetchall()
    loaded: dict[int, RecordingSignature] = {}
    for cid, dur, w, h, has_a, has_v, a_bytes, v_voiced, vis_bytes in rows:
        a_arr = np.frombuffer(bytes(a_bytes), dtype=np.uint32).reshape(-1, 2).copy()
        voiced_arr = np.frombuffer(bytes(v_voiced), dtype=np.uint8).copy()
        vis_arr = np.frombuffer(bytes(vis_bytes), dtype=np.uint64).copy()
        loaded[int(cid)] = RecordingSignature(
            content_id=int(cid),
            duration_s=float(dur),
            width=w,
            height=h,
            has_audio=bool(has_a),
            has_video=bool(has_v),
            audio_hashes=a_arr,
            audio_voiced=voiced_arr,
            visual_hashes=vis_arr,
        )
    for cid, row in files_by_content.items():
        if cid in loaded or not row.path.is_file():
            continue
        try:
            sig = compute_signature(row.path, content_id=cid)
        except (UnreadableMediaError, OSError):
            continue
        catalogue.connection.execute(
            "INSERT INTO recording_signatures (content_id, duration_s, width, height, has_audio, has_video, "
            "audio_hashes, audio_voiced, visual_hashes) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (content_id) DO UPDATE SET duration_s = EXCLUDED.duration_s, width = EXCLUDED.width, "
            "height = EXCLUDED.height, has_audio = EXCLUDED.has_audio, has_video = EXCLUDED.has_video, "
            "audio_hashes = EXCLUDED.audio_hashes, audio_voiced = EXCLUDED.audio_voiced, "
            "visual_hashes = EXCLUDED.visual_hashes, computed_at = now()",
            (
                cid,
                sig.duration_s,
                sig.width,
                sig.height,
                sig.has_audio,
                sig.has_video,
                sig.audio_hashes.tobytes(),
                sig.audio_voiced.tobytes(),
                sig.visual_hashes.tobytes(),
            ),
        )
        loaded[cid] = sig
    return loaded


# --- alignment & 4-gate verification ----------------------------------------------------------------------------------

def _audio_offset(child: RecordingSignature, parent: RecordingSignature) -> float | None:
    """Find δ = t_parent - t_child in seconds by constellation offset voting, or None."""
    if child.audio_hashes.shape[0] < 8 or parent.audio_hashes.shape[0] < 8:
        return None
    index: dict[int, list[int]] = defaultdict(list)
    for h, t_frame in parent.audio_hashes.tolist():
        bucket = index[h]
        if len(bucket) < 32:  # ignore stationary hum hashes that repeat everywhere
            bucket.append(t_frame)

    bins: Counter[int] = Counter()
    raw_deltas: dict[int, list[int]] = defaultdict(list)
    for h, tc in child.audio_hashes.tolist():
        tps = index.get(h)
        if not tps:
            continue
        for tp in tps:
            delta_frames = tp - tc
            if -96 <= delta_frames * FRAME_S <= parent.duration_s + 3.0:
                b = round(delta_frames / 3)  # ~0.096 s bins
                bins[b] += 1
                raw_deltas[b].append(delta_frames)
    if not bins:
        return None
    best_bin, _ = bins.most_common(1)[0]
    cluster: list[int] = []
    for near in (best_bin - 1, best_bin, best_bin + 1):
        cluster.extend(raw_deltas.get(near, ()))
    voiced_s = int(child.audio_voiced.sum())
    min_votes = max(10, int(voiced_s * 0.4))
    if len(cluster) < min_votes:
        return None
    return float(np.median(cluster)) * FRAME_S


def _visual_offset(child: RecordingSignature, parent: RecordingSignature) -> float | None:
    """Find δ = t_parent - t_child in seconds by visual pHash diagonal voting, or None."""
    if child.visual_hashes.size < 3 or parent.visual_hashes.size < 3:
        return None
    votes: Counter[int] = Counter()
    for i, hc in enumerate(child.visual_hashes):
        dists = np.bitwise_count(parent.visual_hashes ^ hc)
        for j in np.flatnonzero(dists <= PHASH_MATCH_BITS):
            delta_steps = int(j) - i
            if -2 <= delta_steps * VISUAL_STEP_S <= parent.duration_s + VISUAL_STEP_S:
                votes[delta_steps] += 1
    if not votes:
        return None
    best_step, top_votes = votes.most_common(1)[0]
    cluster_votes = votes[best_step - 1] + top_votes + votes[best_step + 1]
    if cluster_votes < max(3, int(0.45 * child.visual_hashes.size)):
        return None
    return best_step * VISUAL_STEP_S


def _aligned_audio_times(child: RecordingSignature, parent: RecordingSignature, offset_s: float) -> np.ndarray:
    """Child timestamps (seconds) of constellation pairs matching parent within ±0.25 s of `offset_s`."""
    if child.audio_hashes.shape[0] == 0 or parent.audio_hashes.shape[0] == 0:
        return np.zeros(0, dtype=np.float32)
    index: dict[int, list[int]] = defaultdict(list)
    for h, tp in parent.audio_hashes.tolist():
        if len(index[h]) < 32:
            index[h].append(tp)
    tol_frames = int(round(0.25 / FRAME_S))
    target_frames = offset_s / FRAME_S
    matched_tc: list[float] = []
    for h, tc in child.audio_hashes.tolist():
        tps = index.get(h)
        if tps and any(abs((tp - tc) - target_frames) <= tol_frames for tp in tps):
            matched_tc.append(tc * FRAME_S)
    return np.array(matched_tc, dtype=np.float32) if matched_tc else np.zeros(0, dtype=np.float32)


def _visual_step_distances(child: RecordingSignature, parent: RecordingSignature, offset_s: float) -> np.ndarray:
    """Minimum pHash Hamming distance for each child visual sample against parent near `offset_s` (±1 step)."""
    n_c = child.visual_hashes.size
    n_p = parent.visual_hashes.size
    if n_c == 0 or n_p == 0:
        return np.full(n_c, 64, dtype=np.int32)
    shift = int(round(offset_s / VISUAL_STEP_S))
    out = np.full(n_c, 64, dtype=np.int32)
    for i in range(n_c):
        lo = max(0, i + shift - 1)
        hi = min(n_p, i + shift + 2)
        if lo < hi:
            out[i] = int(np.bitwise_count(parent.visual_hashes[lo:hi] ^ child.visual_hashes[i]).min())
    return out


def evaluate_pair(catalogue: Catalogue, child_sig: RecordingSignature, parent_sig: RecordingSignature,
                  child_file: FileRow, parent_file: FileRow) -> SubclipRecord | None:
    """Evaluate whether `child_sig` is a sub-clip of `parent_sig` and check Gates 1–3. Returns None if unrelated."""
    if (child_sig.duration_s < MIN_SUBCLIP_S
            or parent_sig.duration_s < child_sig.duration_s + MIN_LONGER_BY_S):
        return None

    a_off = _audio_offset(child_sig, parent_sig) if (child_sig.has_audio and parent_sig.has_audio) else None
    v_off = _visual_offset(child_sig, parent_sig) if (child_sig.has_video and parent_sig.has_video) else None
    if a_off is None and v_off is None:
        return None
    if a_off is not None and v_off is not None and abs(a_off - v_off) > 4.0:
        # Audio and visual streams disagree on where the clip sits (e.g. reused music bed over different slides).
        offset_s = a_off
    else:
        offset_s = a_off if a_off is not None else v_off
    assert offset_s is not None

    end_s = offset_s + child_sig.duration_s
    overhang_start = max(0.0, -offset_s)
    overhang_end = max(0.0, end_s - parent_sig.duration_s)

    audio_times = _aligned_audio_times(child_sig, parent_sig, offset_s)
    vis_dists = _visual_step_distances(child_sig, parent_sig, offset_s)

    win_s = 4.0 if child_sig.duration_s >= 16.0 else 2.0
    step_s = win_s / 2.0
    starts = np.arange(0.0, max(0.1, child_sig.duration_s - win_s + 0.01), step_s)
    if starts.size == 0:
        starts = np.array([0.0])

    matched_flags: list[bool] = []
    audio_matched_voiced = 0
    voiced_windows = 0
    visual_matched_count = int((vis_dists <= PHASH_MATCH_BITS).sum()) if vis_dists.size else 0

    for w0 in starts:
        w1 = min(child_sig.duration_s, float(w0 + win_s))
        in_bounds = (w0 + offset_s >= -MAX_OVERHANG_S) and (w1 + offset_s <= parent_sig.duration_s + MAX_OVERHANG_S)
        s0, s1 = int(w0), max(int(w0) + 1, int(np.ceil(w1)))
        c_voiced = bool(child_sig.audio_voiced[s0:min(s1, child_sig.audio_voiced.size)].any())
        ps0 = max(0, int(round(w0 + offset_s)))
        ps1 = max(ps0 + 1, int(np.ceil(w1 + offset_s)))
        p_voiced = bool(parent_sig.audio_voiced[ps0:min(ps1, parent_sig.audio_voiced.size)].any())

        a_hits = int(((audio_times >= w0 - 0.1) & (audio_times <= w1 + 0.1)).sum())
        if c_voiced:
            voiced_windows += 1
            if a_hits >= 2:
                audio_matched_voiced += 1

        vi0 = max(0, int(w0 // VISUAL_STEP_S))
        vi1 = min(vis_dists.size, int(np.ceil(w1 / VISUAL_STEP_S)) + 1)
        best_vis = int(vis_dists[vi0:vi1].min()) if vi0 < vi1 else 64
        vis_ok = (not child_sig.has_video) or (best_vis <= PHASH_MATCH_BITS)

        # If child has both sound and picture, active speech in child must match parent's sound (or silent pause in both
        # while the slide picture agrees); a silent recording relies on picture match alone.
        if not in_bounds:
            ok = False
        elif child_sig.has_audio and c_voiced:
            ok = a_hits >= 2 and (not child_sig.has_video or best_vis <= 18)
        elif child_sig.has_video:
            ok = vis_ok
        else:
            ok = True
        matched_flags.append(ok)

    matched_share = sum(matched_flags) / len(matched_flags)
    audio_cov = (audio_matched_voiced / voiced_windows) if voiced_windows else (1.0 if not child_sig.has_audio else matched_share)
    visual_cov = (visual_matched_count / vis_dists.size) if vis_dists.size else (1.0 if not child_sig.has_video else 0.0)

    if matched_share < 0.45 and audio_cov < 0.45 and visual_cov < 0.55:
        return None  # unrelated recordings

    # Longest contiguous unmatched stretch in child (including any boundary overhang)
    run_windows = max_run = 0
    for ok in matched_flags:
        run_windows = 0 if ok else run_windows + 1
        max_run = max(max_run, run_windows)
    interior_unmatched = (max_run * step_s) if max_run > 0 else 0.0
    max_unmatched_s = max(overhang_start, overhang_end, interior_unmatched if max_run > 0 else 0.0)

    # Gate 1: Full temporal containment
    gate1_ok = (
        overhang_start <= MAX_OVERHANG_S
        and overhang_end <= MAX_OVERHANG_S
        and matched_share >= MIN_MATCHED_SHARE
        and max_unmatched_s <= MAX_UNMATCHED_ACTIVE_S
    )

    # Gate 2: Stream & visual quality parity
    audio_stream_ok = (not child_sig.has_audio) or parent_sig.has_audio
    res_ok = (
        not child_sig.has_video
        or (parent_sig.has_video and (parent_sig.height or 0) >= int(MIN_RESOLUTION_RATIO * (child_sig.height or 0)))
    )
    quality_ok = audio_stream_ok and res_ok

    block_reason: str | None = None
    extraction_verified = False

    if not gate1_ok:
        block_reason = (
            f"partial overlap only ({matched_share:.0%} matched; {max_unmatched_s:.1f}s in this clip is not in "
            f"{parent_file.path.name})"
        )
    elif not audio_stream_ok:
        block_reason = f"this clip has an audio track that {parent_file.path.name} lacks"
    elif not res_ok:
        block_reason = (
            f"this clip has higher video resolution ({child_sig.height}p vs {parent_sig.height}p in "
            f"{parent_file.path.name})"
        )
    else:
        # Gate 3: Parent extraction completeness verification
        extraction_verified, block_reason = _verify_parent_extraction(
            catalogue, child_sig, parent_sig, child_file, parent_file, max(0.0, offset_s), min(parent_sig.duration_s, end_s)
        )

    return SubclipRecord(
        child_content_id=child_sig.content_id,
        parent_content_id=parent_sig.content_id,
        child_file=child_file,
        parent_file=parent_file,
        child_duration_s=child_sig.duration_s,
        parent_duration_s=parent_sig.duration_s,
        offset_s=max(0.0, round(offset_s, 2)),
        end_s=min(round(parent_sig.duration_s, 2), round(end_s, 2)),
        matched_share=round(matched_share, 4),
        audio_coverage=round(audio_cov, 4),
        visual_coverage=round(visual_cov, 4),
        max_unmatched_s=round(max_unmatched_s, 2),
        quality_ok=quality_ok,
        extraction_verified=extraction_verified,
        block_reason=block_reason,
    )


def _verify_parent_extraction(catalogue: Catalogue, child_sig: RecordingSignature, parent_sig: RecordingSignature,
                              child_file: FileRow, parent_file: FileRow,
                              win_start_s: float, win_end_s: float) -> tuple[bool, str | None]:
    """Gate 3: Verify the parent recording is processed, its package passes checked_package, and [win_start_s, win_end_s]
    contains every slide and spoken stretch needed to safely retire `child_file`."""
    from ffdrive.cleanup.propose import checked_package

    parent_id = parent_sig.content_id
    child_id = child_sig.content_id
    if checked_package(catalogue, parent_id, parent_file.sha256) is None:
        return False, f"waiting for {parent_file.path.name} to be processed and verified first"

    # 3a. Visual / slide extraction check over [win_start_s, win_end_s]
    if parent_sig.has_video:
        parent_spans = [
            sp for sp in catalogue.spans_for(parent_id)
            if sp.end_s > win_start_s + 0.5 and sp.start_s < win_end_s - 0.5
        ]
        if not parent_spans and (win_end_s - win_start_s) >= 5.0:
            return False, f"{parent_file.path.name} has no captured slides or speaker thumbnails in this time window"

        if catalogue.step_done(child_id, "slides"):
            parent_slides = [
                catalogue.get_slide(sp.slide_id) for sp in parent_spans
                if sp.kind is ScreenKind.SLIDE and sp.slide_id is not None
            ]
            for sp in catalogue.spans_for(child_id):
                if sp.kind is not ScreenKind.SLIDE or sp.slide_id is None:
                    continue
                c_slide = catalogue.get_slide(sp.slide_id)
                c_text = c_slide.read_text or c_slide.text
                matched_parent = next(
                    (
                        p_slide for p_slide in parent_slides
                        if p_slide.id == c_slide.id
                        or (p_slide.phash ^ c_slide.phash).bit_count() <= PHASH_MATCH_BITS
                        or same_words(c_text, p_slide.read_text or p_slide.text) is True
                    ),
                    None,
                )
                if matched_parent is None:
                    return False, f"a slide captured from {child_file.path.name} was not found in {parent_file.path.name}"
                # Preserve the sharpest / most complete reading on the parent's slide if child read it more cleanly.
                if (c_slide.read_text and matched_parent.id != c_slide.id
                        and c_slide.unread_share is not None
                        and (matched_parent.unread_share is None or c_slide.unread_share < matched_parent.unread_share)):
                    catalogue.set_reading(matched_parent.id, c_slide.read_text, c_slide.unread_share)

    # 3b. Speech / transcript check over [win_start_s, win_end_s]
    voiced_seconds = int(child_sig.audio_voiced.sum())
    if child_sig.has_audio and voiced_seconds >= 5:
        parent_window_sentences = [
            ls for ls in catalogue.sentences_for(parent_id)
            if ls.sentence.end_s > win_start_s - 1.5 and ls.sentence.start_s < win_end_s + 1.5
        ]
        if catalogue.step_done(child_id, "speech"):
            child_words = Counter(w for ls in catalogue.sentences_for(child_id) for w in words_of(ls.sentence.text))
            if child_words.total() >= 6:
                parent_words = Counter(w for ls in parent_window_sentences for w in words_of(ls.sentence.text))
                covered = sum(min(count, parent_words[w]) for w, count in child_words.items())
                recall = covered / child_words.total()
                if recall < 0.85:
                    return False, (
                        f"parent transcript covers only {recall:.0%} of the words transcribed from {child_file.path.name}"
                    )
        else:
            all_parent_sentences = catalogue.sentences_for(parent_id)
            if all_parent_sentences and voiced_seconds >= 8 and not parent_window_sentences:
                return False, f"{parent_file.path.name} has no transcribed sentences in this clip's time window"

    return True, None


def refresh_subclips(catalogue: Catalogue) -> list[SubclipRecord]:
    """Detect and verify all recording sub-clip relationships across active files, updating `recording_subclips`."""
    active_recordings = [
        row for row in Inventory(catalogue).files(("active",))
        if row.content_id is not None and content_kind(row.path) == "recording"
    ]
    by_content: dict[int, list[FileRow]] = defaultdict(list)
    for row in active_recordings:
        assert row.content_id is not None
        by_content[row.content_id].append(row)

    # Pick the primary kept copy per distinct recording content.
    representative: dict[int, FileRow] = {
        cid: sorted(rows, key=_keep_rank)[0] for cid, rows in by_content.items()
    }
    if len(representative) < 2:
        catalogue.connection.execute("DELETE FROM recording_subclips")
        return []

    sigs = ensure_signatures(catalogue, representative)
    if len(sigs) < 2:
        catalogue.connection.execute("DELETE FROM recording_subclips")
        return []

    # Compare shorter candidates against longer candidates; pick the best (longest verified) parent per child.
    ordered_ids = sorted(sigs, key=lambda cid: (sigs[cid].duration_s, cid))
    chosen: dict[int, SubclipRecord] = {}
    for idx, child_id in enumerate(ordered_ids):
        candidates: list[SubclipRecord] = []
        for parent_id in ordered_ids[idx + 1 :]:
            rec = evaluate_pair(
                catalogue,
                sigs[child_id],
                sigs[parent_id],
                representative[child_id],
                representative[parent_id],
            )
            if rec is not None:
                candidates.append(rec)
        if candidates:
            # Prefer a ready-to-clean parent, then Gate 1+2 valid parent, then longest master parent (avoids A->B->C chains).
            candidates.sort(
                key=lambda r: (
                    r.ready_to_clean,
                    r.quality_ok and r.matched_share >= MIN_MATCHED_SHARE and r.max_unmatched_s <= MAX_UNMATCHED_ACTIVE_S,
                    r.parent_duration_s,
                    r.matched_share,
                ),
                reverse=True,
            )
            chosen[child_id] = candidates[0]

    with catalogue.transaction():
        catalogue.connection.execute("DELETE FROM recording_subclips")
        for rec in chosen.values():
            catalogue.connection.execute(
                "INSERT INTO recording_subclips (child_content_id, parent_content_id, offset_s, end_s, "
                "matched_share, audio_coverage, visual_coverage, max_unmatched_s, quality_ok, extraction_verified, "
                "block_reason, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())",
                (
                    rec.child_content_id,
                    rec.parent_content_id,
                    rec.offset_s,
                    rec.end_s,
                    rec.matched_share,
                    rec.audio_coverage,
                    rec.visual_coverage,
                    rec.max_unmatched_s,
                    rec.quality_ok,
                    rec.extraction_verified,
                    rec.block_reason,
                ),
            )
    return sorted(chosen.values(), key=lambda r: (-r.child_file.size_bytes, str(r.child_file.path)))


def list_subclips(catalogue: Catalogue, *, refresh: bool = False) -> list[SubclipRecord]:
    """Return current sub-clip records across active recordings (recomputing only when `refresh=True` or none stored)."""
    if refresh:
        return refresh_subclips(catalogue)
    active_recordings = [
        row for row in Inventory(catalogue).files(("active",))
        if row.content_id is not None and content_kind(row.path) == "recording"
    ]
    by_content: dict[int, list[FileRow]] = defaultdict(list)
    for row in active_recordings:
        assert row.content_id is not None
        by_content[row.content_id].append(row)
    representative = {cid: sorted(rows, key=_keep_rank)[0] for cid, rows in by_content.items()}
    if len(representative) < 2:
        return []
    rows = catalogue.connection.execute(
        "SELECT s.child_content_id, s.parent_content_id, cs.duration_s, ps.duration_s, s.offset_s, s.end_s, "
        "s.matched_share, s.audio_coverage, s.visual_coverage, s.max_unmatched_s, s.quality_ok, "
        "s.extraction_verified, s.block_reason "
        "FROM recording_subclips s "
        "JOIN recording_signatures cs ON cs.content_id = s.child_content_id "
        "JOIN recording_signatures ps ON ps.content_id = s.parent_content_id"
    ).fetchall()
    if not rows:
        return refresh_subclips(catalogue)
    out: list[SubclipRecord] = []
    for (c_id, p_id, c_dur, p_dur, off_s, end_s, m_share, a_cov, v_cov, max_un, q_ok, ex_ok, reason) in rows:
        if c_id in representative and p_id in representative:
            out.append(
                SubclipRecord(
                    child_content_id=int(c_id),
                    parent_content_id=int(p_id),
                    child_file=representative[int(c_id)],
                    parent_file=representative[int(p_id)],
                    child_duration_s=float(c_dur),
                    parent_duration_s=float(p_dur),
                    offset_s=float(off_s),
                    end_s=float(end_s),
                    matched_share=float(m_share),
                    audio_coverage=float(a_cov),
                    visual_coverage=float(v_cov),
                    max_unmatched_s=float(max_un),
                    quality_ok=bool(q_ok),
                    extraction_verified=bool(ex_ok),
                    block_reason=reason,
                )
            )
    return sorted(out, key=lambda r: (-r.child_file.size_bytes, str(r.child_file.path)))
