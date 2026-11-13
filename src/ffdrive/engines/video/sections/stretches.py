"""Disk-backed full-resolution frame stash, span candidates, and settled-stretch extraction."""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import shutil
import tempfile
import weakref

import cv2
import numpy as np

from ffdrive.engines.video.sections.area import focus_sharpness, phash_int
from ffdrive.engines.video.sections.session import (
    VideoSession,
    cells_differ,
    refine_boundary_pts,
)
from ffdrive.engines.video.sections.timeline import TimelineTensors


class FrameStash:
    """Keeps full-resolution pictures in a unique temp folder inside `work` so memory holds only 640px thumbnails."""

    def __init__(self, work: Path):
        work.mkdir(parents=True, exist_ok=True)
        self.folder = Path(tempfile.mkdtemp(prefix="_sections_frames_", dir=work))
        self._seq = 0
        self._finalizer = weakref.finalize(self, shutil.rmtree, self.folder, True)

    def save(self, image_bgr: np.ndarray) -> tuple[Path, np.ndarray, int, float]:
        self._seq += 1
        dest = self.folder / f"{self._seq:04d}.png"
        if not cv2.imwrite(str(dest), image_bgr, [cv2.IMWRITE_PNG_COMPRESSION, 1]):
            raise RuntimeError(f"could not write stashed frame {dest}")
        h, w = image_bgr.shape[:2]
        scale = min(1.0, 360.0 / max(1, w, h))
        tw, th = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        thumb = cv2.resize(image_bgr, (tw, th), interpolation=cv2.INTER_AREA) if (tw, th) != (w, h) else image_bgr.copy()
        phash = phash_int(image_bgr)
        sharp = focus_sharpness(cv2.cvtColor(thumb, cv2.COLOR_BGR2GRAY))
        return dest, thumb, phash, sharp

    def save_temp_ocr(self, image_bgr: np.ndarray) -> Path:
        self._seq += 1
        dest = self.folder / f"{self._seq:04d}_ocr.png"
        if not cv2.imwrite(str(dest), image_bgr, [cv2.IMWRITE_PNG_COMPRESSION, 1]):
            raise RuntimeError(f"could not write temporary OCR frame {dest}")
        return dest

    def load(self, path: Path) -> np.ndarray:
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None:
            raise RuntimeError(f"stashed frame is missing or unreadable: {path}")
        return img

    def load_ocr(self, path: Path) -> np.ndarray:
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None:
            raise RuntimeError(f"temporary OCR frame is missing or unreadable: {path}")
        return img

    def cleanup(self) -> None:
        self._finalizer.detach()
        shutil.rmtree(self.folder, ignore_errors=True)


@dataclass
class SpanCandidate:
    kind: str  # "slide", "slide_with_motion", "motion_demo", "camera_people", "blank"
    start_s: float
    end_s: float
    crop_box: tuple[int, int, int, int]
    frame_path: Path | None = None
    thumb_bgr: np.ndarray | None = None
    phash: int = 0
    sharpness: float = 0.0
    static_mask: np.ndarray | None = None  # scaled to thumb_bgr shape when present
    text: str = ""


def make_candidate(stash: FrameStash, kind: str, start_s: float, end_s: float, crop_box: tuple[int, int, int, int],
                   image_bgr: np.ndarray | None = None, text: str = "",
                   static_mask: np.ndarray | None = None) -> SpanCandidate:
    if image_bgr is None or image_bgr.size == 0:
        return SpanCandidate(kind=kind, start_s=start_s, end_s=end_s, crop_box=crop_box, text=text)
    path, thumb, phash, sharp = stash.save(image_bgr)
    thumb_mask: np.ndarray | None = None
    if static_mask is not None:
        th, tw = thumb.shape[:2]
        thumb_mask = cv2.resize(static_mask.astype(np.uint8), (tw, th), interpolation=cv2.INTER_NEAREST) > 0
    return SpanCandidate(
        kind=kind, start_s=start_s, end_s=end_s, crop_box=crop_box, frame_path=path,
        thumb_bgr=thumb, phash=phash, sharpness=sharp, static_mask=thumb_mask, text=text,
    )


def select_sharpest_timestamp(tt: TimelineTensors, st_s: float, seen_s: float, en_s: float) -> float:
    """Pick the sharpest settled moment near the completed end of `[st_s, min(seen_s, en_s)]`."""
    hi = min(seen_s - 0.05, en_s - 0.25)
    lo = min(hi, st_s + 0.20)
    if hi <= lo + 0.15:
        return max(st_s, min(seen_s, en_s - 0.10))
    cand_ts = np.linspace(max(lo, hi - 1.5), hi, num=3)
    best_t = float(cand_ts[-1])
    best_focus = -1.0
    n_f = len(tt.frames)
    has_pre = len(tt.focus_scores) == n_f
    has_attn = len(tt.attn_novelty) == n_f
    for ct in cand_ts:
        fi = max(0, min(n_f - 1, int(round(ct * tt.fps))))
        foc = float(tt.focus_scores[fi]) if has_pre else focus_sharpness(tt.frames[fi])
        if has_attn:
            foc *= max(0.25, 1.0 - 0.65 * float(tt.attn_novelty[fi]))
        if foc >= best_focus * 0.97:
            best_focus = max(best_focus, foc)
            best_t = float(ct)
    return best_t


def is_continuous_interaction_gap(tt: TimelineTensors, gap_start_s: float, gap_end_s: float,
                                  outside_crop: np.ndarray) -> bool:
    """Distinguish sustained UI interaction or scrolling (>= 2.2 s) from clicked-past slide scrubs."""
    dur = gap_end_s - gap_start_s
    if dur < 2.2:
        return False
    m_steps = tt.cell_score.shape[0]
    s0 = max(0, min(m_steps - 1, int(math.floor(gap_start_s * tt.fps))))
    s1 = max(s0 + 1, min(m_steps, int(math.ceil(gap_end_s * tt.fps))))
    min_gap_steps = max(2, int(round(2.0 * tt.fps)))
    if s1 - s0 < min_gap_steps:
        return False

    k3 = np.ones((3, 3), np.uint8)
    non_cut_active = 0
    cur_consec = 0
    max_consec = 0
    for s in range(s0, s1):
        is_cut = bool(s < len(tt.cut_impulse) and tt.cut_impulse[s])
        ov_dil = cv2.dilate(
            (tt.overlay_mask[min(len(tt.overlay_mask) - 1, s)] | tt.caption_band_mask).astype(np.uint8), k3
        ) > 0
        valid = ~(outside_crop | ov_dil)
        n_chg = int(((tt.cell_score[s] >= tt.thresh) & valid).sum())
        sparse_hit = n_chg == 0 and valid.any() and int(tt.cell_max[s][valid].max()) >= tt.px_delta + 14
        if (n_chg >= 1 or sparse_hit) and not is_cut:
            non_cut_active += 1
            cur_consec += 1
            max_consec = max(max_consec, cur_consec)
        else:
            cur_consec = 0

    c_hi = max(2, int(round(2.0 * tt.fps)))
    c_lo = max(2, int(round(1.5 * tt.fps)))
    act_12s = max(4, int(round(4.0 * tt.fps)))
    return max_consec >= c_hi or (dur >= 12.0 and non_cut_active >= act_12s and max_consec >= c_lo)


def blinking_cursor_mask(tt: TimelineTensors, f0: int, f1: int, outside_crop: np.ndarray) -> np.ndarray:
    """Detect localized (<= 1.5% grid) periodic `A -> B -> A` blinking cursors without masking non-repeating scrubs."""
    gh, gw = outside_crop.shape
    s_hi = min(len(tt.cell_max), max(f0, f1 - 1))
    if s_hi - f0 < 4:
        return np.zeros((gh, gw), dtype=bool)
    valid_canvas = ~(outside_crop | tt.caption_band_mask)
    cand = ((tt.cell_max[f0:s_hi] > tt.px_delta).sum(axis=0) >= 3) & valid_canvas
    if not cand.any():
        return np.zeros((gh, gw), dtype=bool)

    max_step_cells = max(24, int(0.025 * gh * gw))
    frame_cache: dict[int, np.ndarray] = {}

    def _get_fr(idx: int) -> np.ndarray:
        fr = frame_cache.get(idx)
        if fr is None:
            if len(frame_cache) >= 6:
                frame_cache.pop(next(iter(frame_cache)))
            fr = tt.frames[idx]
            frame_cache[idx] = fr
        return fr

    returns = np.zeros((gh, gw), dtype=np.int32)
    cand_ys, cand_xs = np.nonzero(cand)
    for s in range(f0 + 1, s_hi):
        step_chg = tt.cell_max[s] > tt.px_delta
        if not bool(step_chg[cand].any()):
            continue
        if int((step_chg & valid_canvas).sum()) > max_step_cells:
            continue
        fi = s + 1
        f_now = _get_fr(fi)
        f_p2 = _get_fr(fi - 2)
        f_p3 = _get_fr(fi - 3) if fi - 3 >= f0 else None
        for cy, cx in zip(cand_ys.tolist(), cand_xs.tolist()):
            if not step_chg[cy, cx]:
                continue
            y0, x0 = cy * 8, cx * 8
            p_now = f_now[y0 : y0 + 8, x0 : x0 + 8]
            if int(np.max(cv2.absdiff(p_now, f_p2[y0 : y0 + 8, x0 : x0 + 8]))) <= 12 or (
                f_p3 is not None and int(np.max(cv2.absdiff(p_now, f_p3[y0 : y0 + 8, x0 : x0 + 8]))) <= 12
            ):
                returns[cy, cx] += 1

    blinking = returns >= 2
    n_blink = int(blinking.sum())
    if n_blink == 0 or n_blink > max(24, int(0.015 * gh * gw)):
        return np.zeros((gh, gw), dtype=bool)
    return cv2.dilate(blinking.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0


def extract_settled_stretches(session: VideoSession, tt: TimelineTensors, f0: int, f1: int,
                              r_start_s: float, r_end_s: float, outside_crop: np.ndarray,
                              min_stretch_s: float) -> list[tuple[float, float, float]]:
    """Find stretches `(start_s, end_s, last_seen_s)` inside `[f0, f1)` where the unmasked slide stays still."""
    step_s = tt.step_s
    min_steps = max(2, int(round(min_stretch_s / step_s)))
    eff_outside = outside_crop | blinking_cursor_mask(tt, f0, f1, outside_crop)

    def joint_mask(fa: int, fb: int) -> np.ndarray:
        oa = tt.overlay_mask[min(len(tt.overlay_mask) - 1, fa)]
        ob = tt.overlay_mask[min(len(tt.overlay_mask) - 1, fb)]
        osc_u = cv2.dilate((oa | ob | tt.caption_band_mask).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
        return eff_outside | osc_u

    ref_idx = f0
    ref_seen_idx = f0
    cand_idx: int | None = None
    cand_seen_idx = f0
    cur_start_s = r_start_s
    stretches: list[tuple[float, float, float]] = []

    def prev_end_before(cut_s: float, exit_m: np.ndarray) -> float:
        if cut_s - (ref_seen_idx * step_s) > 1.5:
            exit_coarse = (ref_seen_idx + 1) * step_s
            refined = refine_boundary_pts(
                session, exit_coarse, exit_m, tt.tw, tt.th, tt.thresh,
                direction="exit", px_delta=tt.px_delta, max_end_s=r_end_s, step_s=step_s,
            )
            return max(cur_start_s, min(cut_s, refined))
        return cut_s

    def confirm_cut(c_idx: int, c_seen: int) -> None:
        nonlocal cur_start_s, ref_idx, ref_seen_idx
        cut_m = joint_mask(ref_idx, c_idx)
        raw_cut = refine_boundary_pts(
            session, c_idx * step_s, cut_m, tt.tw, tt.th, tt.thresh,
            px_delta=tt.px_delta, max_end_s=r_end_s, step_s=step_s,
        )
        cut_s = max(cur_start_s, min(r_end_s, raw_cut))
        stretches.append((cur_start_s, prev_end_before(cut_s, cut_m), ref_seen_idx * step_s))
        cur_start_s = cut_s
        ref_idx, ref_seen_idx = c_idx, c_seen

    for fi in range(f0 + 1, f1):
        m = joint_mask(ref_idx, fi)
        if not cells_differ(tt.frames[fi], tt.frames[ref_idx], m, tt.thresh, tt.px_delta):
            cand_idx = None
            ref_seen_idx = fi
            continue

        if cand_idx is None:
            cand_idx, cand_seen_idx = fi, fi
            continue

        m_cand = joint_mask(cand_idx, fi)
        if cells_differ(tt.frames[fi], tt.frames[cand_idx], m_cand, tt.thresh, tt.px_delta):
            if (cand_seen_idx - cand_idx + 1) >= min_steps:
                confirm_cut(cand_idx, cand_seen_idx)
            cand_idx, cand_seen_idx = fi, fi
        else:
            cand_seen_idx = fi
            if (fi - cand_idx + 1) >= min_steps:
                confirm_cut(cand_idx, cand_seen_idx)
                cand_idx = None

    if cand_idx is not None and (r_end_s - cand_idx * step_s) >= min_stretch_s - 0.25:
        confirm_cut(cand_idx, cand_seen_idx)

    final_end = r_end_s
    if r_end_s - (ref_seen_idx * step_s) >= 2.2:
        final_end = prev_end_before(r_end_s, joint_mask(ref_idx, min(max(f0, f1 - 1), ref_seen_idx + 1)))
    stretches.append((cur_start_s, final_end, ref_seen_idx * step_s))
    return stretches


def recover_gap_subholds(session: VideoSession, tt: TimelineTensors, gap_start_s: float, gap_end_s: float,
                         outside_crop: np.ndarray, min_hold_s: float = 2.0) -> list[tuple[float, float, float]]:
    """Recover settled intermediate holds (`>= min_hold_s`) inside a multi-click gap between longer stretches."""
    step_s = tt.step_s
    min_steps = max(2, int(round(min_hold_s / step_s)))
    n_frames = len(tt.frames)
    s0 = max(0, min(n_frames - 1, int(math.ceil(gap_start_s * tt.fps))))
    s1 = max(s0, min(n_frames, int(math.floor(gap_end_s * tt.fps)) + 1))
    if s1 - s0 < min_steps:
        return []

    k3 = np.ones((3, 3), np.uint8)
    eff_outside = outside_crop | blinking_cursor_mask(tt, s0, s1, outside_crop)

    def jmask(fa: int, fb: int) -> np.ndarray:
        oa = tt.overlay_mask[min(len(tt.overlay_mask) - 1, fa)]
        ob = tt.overlay_mask[min(len(tt.overlay_mask) - 1, fb)]
        return eff_outside | (cv2.dilate((oa | ob | tt.caption_band_mask).astype(np.uint8), k3) > 0)

    holds: list[tuple[int, int]] = []
    run_start = s0
    for fi in range(s0 + 1, s1):
        if cells_differ(tt.frames[fi], tt.frames[run_start], jmask(run_start, fi), tt.thresh, tt.px_delta):
            if fi - run_start >= min_steps:
                holds.append((run_start, fi - 1))
            run_start = fi
    if s1 - run_start >= min_steps:
        holds.append((run_start, s1 - 1))

    out: list[tuple[float, float, float]] = []
    for h0, h1 in holds:
        hs = (gap_start_s if h0 == s0 else max(gap_start_s, refine_boundary_pts(
            session, h0 * step_s, jmask(max(0, h0 - 1), h0), tt.tw, tt.th, tt.thresh,
            px_delta=tt.px_delta, max_end_s=gap_end_s, step_s=step_s,
        )))
        he = (gap_end_s if h1 == s1 - 1 else min(gap_end_s, refine_boundary_pts(
            session, (h1 + 1) * step_s, jmask(h1, min(n_frames - 1, h1 + 1)), tt.tw, tt.th, tt.thresh,
            direction="exit", px_delta=tt.px_delta, max_end_s=gap_end_s, step_s=step_s,
        )))
        if he - hs >= min_hold_s - 0.15:
            out.append((hs, he, h1 * step_s))
    return out
