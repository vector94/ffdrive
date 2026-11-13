"""Coarse-to-fine slide arbiter: deterministic build/spotlight geometry + priority-ranked VLM tasks."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import cv2
import numpy as np

from ffdrive.core.models import Sentence
from ffdrive.core.readable import span
from ffdrive.core.words import numbers_conflict, words_of
from ffdrive.engines.ocr.interface import OcrEngine
from ffdrive.engines.video.saffron import AgenticConfig
from ffdrive.engines.video.saffron.scanner import (
    SlideArea,
    Stretch,
    read_slide_text,
    zoom_best_frame_in_window,
)
from ffdrive.engines.video.saffron.speech_cues import (
    DeicticGap,
    find_unbacked_deictic_gaps,
    has_enumerative_cue,
    spoken_between,
)
from ffdrive.engines.video.saffron.vlm import OllamaVlmAgent
from ffdrive.engines.video.interface import Log

THUMB_WIDTH = 320
BT_PIXEL_DELTA = 32
BUILD_GAP_S = 1.0
STILL_SHOWN_SHARE = 0.90


@dataclass
class StagedItem:
    """Disk-backed candidate screen state holding only a small thumbnail in RAM."""

    start_s: float
    end_s: float
    kind: Literal["slide", "speaker"]
    frame_path: Path
    thumb_bgr: np.ndarray
    text: str
    edge_density: float
    seen_end_s: float | None = None
    dropped: bool = False


def make_thumb(image_bgr: np.ndarray) -> np.ndarray:
    h, w = image_bgr.shape[:2]
    if w <= THUMB_WIDTH:
        return image_bgr.copy()
    return cv2.resize(
        image_bgr,
        (THUMB_WIDTH, max(16, round(h * THUMB_WIDTH / float(w)))),
        interpolation=cv2.INTER_AREA,
    )


def save_staged_png(folder: Path, idx: int, image_bgr: np.ndarray) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"item_{idx:04d}.png"
    ok, buf = cv2.imencode(".png", image_bgr)
    if not ok:
        raise RuntimeError(f"failed to encode staged PNG for {path}")
    path.write_bytes(buf.tobytes())
    return path


def load_staged_png(path: Path) -> np.ndarray | None:
    if not path.is_file():
        return None
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)


def bt_3ch_map(a_bgr: np.ndarray, b_bgr: np.ndarray) -> np.ndarray:
    """3-channel subpixel-tolerant Birchfield-Tomasi difference map."""
    if a_bgr.shape != b_bgr.shape:
        b_bgr = cv2.resize(b_bgr, (a_bgr.shape[1], a_bgr.shape[0]), interpolation=cv2.INTER_AREA)
    k3 = np.ones((3, 3), np.uint8)
    ai, bi = a_bgr.astype(np.int16), b_bgr.astype(np.int16)
    dab = np.maximum(0, np.maximum(ai - cv2.dilate(b_bgr, k3).astype(np.int16), cv2.erode(b_bgr, k3).astype(np.int16) - ai))
    dba = np.maximum(0, np.maximum(bi - cv2.dilate(a_bgr, k3).astype(np.int16), cv2.erode(a_bgr, k3).astype(np.int16) - bi))
    return np.max(np.maximum(dab, dba), axis=2)


def bt_3ch_share(a_bgr: np.ndarray, b_bgr: np.ndarray) -> float:
    if a_bgr.size == 0 or b_bgr.size == 0:
        return 1.0
    return float((bt_3ch_map(a_bgr, b_bgr) > BT_PIXEL_DELTA).mean())


def has_spotlight_shift(a_bgr: np.ndarray, b_bgr: np.ndarray) -> bool:
    """True when a colored/bright highlight border shifts across distinct spatial cards/regions."""
    if a_bgr.size == 0 or b_bgr.size == 0:
        return False
    if a_bgr.shape != b_bgr.shape:
        b_bgr = cv2.resize(b_bgr, (a_bgr.shape[1], a_bgr.shape[0]), interpolation=cv2.INTER_AREA)
    va = np.max(a_bgr, axis=2).astype(np.int16)
    vb = np.max(b_bgr, axis=2).astype(np.int16)
    k3 = np.ones((3, 3), np.uint8)
    gain_a = (va - cv2.dilate(vb.astype(np.uint8), k3).astype(np.int16)) > 26
    gain_b = (vb - cv2.dilate(va.astype(np.uint8), k3).astype(np.int16)) > 26
    sa, sb = float(gain_a.mean()), float(gain_b.mean())
    if sa < 0.011 or sb < 0.011:
        return False
    h, w = va.shape
    ya, xa = np.nonzero(gain_a)
    yb, xb = np.nonzero(gain_b)
    dist = float(np.hypot((xa.mean() - xb.mean()) / max(1, w), (ya.mean() - yb.mean()) / max(1, h)))
    return dist >= 0.11


def _still_shown_3ch(earlier_bgr: np.ndarray, later_bgr: np.ndarray) -> float:
    if earlier_bgr.shape != later_bgr.shape:
        later_bgr = cv2.resize(later_bgr, (earlier_bgr.shape[1], earlier_bgr.shape[0]), interpolation=cv2.INTER_AREA)
    va = np.max(earlier_bgr, axis=2).astype(np.int16)
    bg = int(np.median(va))
    drawn = np.abs(va - bg) > BT_PIXEL_DELTA
    if int(drawn.sum()) < 40:
        return 1.0
    diff = bt_3ch_map(earlier_bgr, later_bgr) <= BT_PIXEL_DELTA
    return float((drawn & diff).sum()) / float(drawn.sum())


def consolidate_deterministic_builds(items: list[StagedItem], log: Log) -> None:
    """Fold obvious identical repeats, progressive builds, and tiny intra-card micro-highlights without LLM cost."""
    prev: StagedItem | None = None
    for curr in items:
        if curr.dropped:
            continue
        if curr.kind != "slide":
            prev = None
            continue
        if prev is not None and not prev.dropped and (curr.start_s - prev.end_s) <= BUILD_GAP_S:
            spot = has_spotlight_shift(prev.thumb_bgr, curr.thumb_bgr)
            num_clash = numbers_conflict(prev.text, curr.text)
            diff_3ch = bt_3ch_share(prev.thumb_bgr, curr.thumb_bgr)
            still = _still_shown_3ch(prev.thumb_bgr, curr.thumb_bgr)
            we, wl = Counter(words_of(prev.text)), Counter(words_of(curr.text))

            identical_repeat = not spot and not num_clash and (
                diff_3ch <= 0.0015 or (diff_3ch <= 0.008 and still >= 0.95)
            )
            additive_build = (
                not spot
                and not num_clash
                and we.total() >= 1
                and we.total() < wl.total()
                and not (we - wl)
                and still >= STILL_SHOWN_SHARE
            )
            micro_highlight = not spot and not num_clash and diff_3ch <= 0.032 and still >= 0.96

            if identical_repeat or additive_build or micro_highlight:
                log(
                    "joined",
                    f"{span(prev.start_s, prev.end_s)} joined to the picture after it: a build step of one slide",
                    {"start_s": float(prev.start_s), "end_s": float(prev.end_s), "next_start_s": float(curr.start_s)},
                )
                curr.start_s = prev.start_s
                prev.dropped = True
        prev = curr


def merge_ocr_and_vlm_text(ocr_text: str, vlm_text: str) -> str:
    """Combine VLM diagram/slide reading with clean OCR tokens so neither labels nor exact numbers are lost."""
    vlm_clean = vlm_text.strip()
    ocr_clean = ocr_text.strip()
    if not vlm_clean:
        return ocr_clean
    if len(words_of(ocr_clean)) <= 2:
        return vlm_clean
    vlm_words = set(words_of(vlm_clean))
    extra = [tok for tok in ocr_clean.split() if any(w not in vlm_words for w in words_of(tok))]
    return f"{vlm_clean}\n{' '.join(extra)}".strip() if extra else vlm_clean


@dataclass(frozen=True)
class _AgentTask:
    priority: float
    order_s: float
    kind: Literal["gap_rescue", "inspect_diagram", "compare_pair"]
    gap: DeicticGap | None = None
    item_idx: int = -1
    pair_indices: tuple[int, int] = (-1, -1)


def run_agentic_refinement(
    *,
    video: Path,
    area: SlideArea,
    brief_holds: list[Stretch],
    items: list[StagedItem],
    speech: Sequence[Sentence],
    duration_s: float,
    frames_dir: Path,
    ocr: OcrEngine,
    vlm: OllamaVlmAgent,
    config: AgenticConfig,
    log: Log,
    progress: Callable[[float], None] | None = None,
) -> list[StagedItem]:
    """Rank ambiguous visual/spoken moments across the recording and resolve top items within `vlm.budget_remaining`."""
    if vlm.budget_remaining <= 0:
        return [it for it in items if not it.dropped]

    tasks: list[_AgentTask] = []

    # 1. Spoken visual pointers during uncovered gaps (highest priority)
    # Use `seen_end_s` so unconfirmed bridge tails (such as a 1.5s clicked-past slide) remain rescuable when referenced.
    if config.rescue_spoken_gaps and speech:
        covered = [
            (it.start_s, it.seen_end_s if it.seen_end_s is not None else it.end_s)
            for it in items
            if not it.dropped and it.kind == "slide" and (it.seen_end_s if it.seen_end_s is not None else it.end_s) > it.start_s
        ]
        for gap in find_unbacked_deictic_gaps(speech, covered, duration_s):
            tasks.append(_AgentTask(priority=3.0 + gap.score, order_s=gap.probe_start_s, kind="gap_rescue", gap=gap))

    # 2. Graphical/dark slides where OCR found <= 4 words (diagram transcription + B-roll filtering)
    if config.read_diagrams:
        for idx, it in enumerate(items):
            if it.dropped or it.kind != "slide":
                continue
            if len(words_of(it.text)) <= 4 and it.edge_density >= 0.012:
                hold_bonus = min(0.25, (it.end_s - it.start_s) / 60.0)
                prio = 2.0 + min(0.7, 4.0 * it.edge_density) + hold_bonus
                tasks.append(_AgentTask(priority=prio, order_s=it.start_s, kind="inspect_diagram", item_idx=idx))

    # 3. Borderline adjacent slide transitions (ambiguous build vs distinct narrated step)
    surviving_idxs = [i for i, it in enumerate(items) if not it.dropped and it.kind == "slide"]
    for i_pos in range(len(surviving_idxs) - 1):
        ia, ib = surviving_idxs[i_pos], surviving_idxs[i_pos + 1]
        a, b = items[ia], items[ib]
        if (b.start_s - a.end_s) > 2.0:
            continue
        if has_spotlight_shift(a.thumb_bgr, b.thumb_bgr):
            continue  # already deterministically distinct spotlighted regions
        diff_3ch = bt_3ch_share(a.thumb_bgr, b.thumb_bgr)
        if 0.015 <= diff_3ch <= 0.22:
            spoken = spoken_between(speech, a.start_s, b.end_s, pad_s=0.5)
            enum_bonus = 0.35 if has_enumerative_cue(spoken) else 0.0
            tasks.append(
                _AgentTask(
                    priority=1.0 + enum_bonus + (0.25 - diff_3ch),
                    order_s=a.start_s,
                    kind="compare_pair",
                    pair_indices=(ia, ib),
                )
            )

    if not tasks:
        if progress is not None:
            progress(1.0)
        return [it for it in items if not it.dropped]

    tasks.sort(key=lambda t: (-t.priority, t.order_s))
    planned = min(len(tasks), vlm.budget_remaining)
    rescued: list[StagedItem] = []
    next_png_idx = len(items) + 1
    completed = 0

    for task in tasks:
        if vlm.budget_remaining <= 0:
            break

        if task.kind == "gap_rescue" and task.gap is not None:
            gap = task.gap
            zoomed = zoom_best_frame_in_window(
                video, gap.probe_start_s, gap.probe_end_s, area=area, brief_holds=brief_holds
            )
            if zoomed is None:
                continue
            best_t, clean_bgr = zoomed
            thumb = make_thumb(clean_bgr)
            # Skip only when pixel-identical to an adjacent already-captured slide
            if any(
                not it.dropped
                and it.kind == "slide"
                and abs(best_t - 0.5 * (it.start_s + it.end_s)) <= 12.0
                and not has_spotlight_shift(thumb, it.thumb_bgr)
                and bt_3ch_share(thumb, it.thumb_bgr) <= 0.002
                and _still_shown_3ch(thumb, it.thumb_bgr) >= 0.96
                for it in items
            ):
                continue

            verdict = vlm.inspect_frame(clean_bgr, spoken=gap.spoken, purpose=f"spoken {gap.cue_label}")
            completed += 1
            if progress is not None:
                progress(min(1.0, completed / max(1, planned)))
            if verdict is None:
                continue
            if verdict.keep and verdict.kind == "slide":
                ocr_txt = read_slide_text(clean_bgr, ocr)
                merged_txt = merge_ocr_and_vlm_text(ocr_txt, verdict.visible_text)
                png_path = save_staged_png(frames_dir, next_png_idx, clean_bgr)
                next_png_idx += 1
                gray = cv2.cvtColor(clean_bgr, cv2.COLOR_BGR2GRAY)
                edges = float((cv2.Canny(gray, 35, 100) > 0).mean())
                rescued.append(
                    StagedItem(
                        start_s=gap.probe_start_s,
                        end_s=gap.probe_end_s,
                        kind="slide",
                        frame_path=png_path,
                        thumb_bgr=thumb,
                        text=merged_txt,
                        edge_density=edges,
                    )
                )
                log(
                    "agent_rescue",
                    f"{span(gap.probe_start_s, gap.probe_end_s)} rescued from spoken cue ({gap.cue_label}): {verdict.reason}",
                    {
                        "start_s": gap.probe_start_s,
                        "end_s": gap.probe_end_s,
                        "cue": gap.cue_label,
                        "calls_used": vlm.calls_used,
                    },
                )
            else:
                log(
                    "agent_skip_gap",
                    f"{span(gap.probe_start_s, gap.probe_end_s)} checked for spoken cue and skipped ({verdict.kind}): {verdict.reason}",
                    {"start_s": gap.probe_start_s, "end_s": gap.probe_end_s, "kind": verdict.kind, "calls_used": vlm.calls_used},
                )

        elif task.kind == "inspect_diagram":
            it = items[task.item_idx]
            if it.dropped or it.kind != "slide":
                continue
            img = load_staged_png(it.frame_path)
            if img is None:
                continue
            spoken = spoken_between(speech, it.start_s, it.end_s)
            verdict = vlm.inspect_frame(img, spoken=spoken, purpose="graphical frame with sparse OCR")
            completed += 1
            if progress is not None:
                progress(min(1.0, completed / max(1, planned)))
            if verdict is None:
                continue
            if verdict.kind in ("broll", "blank") or (not verdict.keep and verdict.kind != "speaker" and len(words_of(it.text)) <= 1):
                it.dropped = True
                log(
                    "agent_drop_broll",
                    f"{span(it.start_s, it.end_s)} dropped by vision model ({verdict.kind}): {verdict.reason}",
                    {"start_s": it.start_s, "end_s": it.end_s, "kind": verdict.kind, "calls_used": vlm.calls_used},
                )
            elif verdict.kind == "speaker":
                it.kind = "speaker"
                it.text = ""
                log(
                    "agent_speaker",
                    f"{span(it.start_s, it.end_s)} marked as speaker by vision model: {verdict.reason}",
                    {"start_s": it.start_s, "end_s": it.end_s, "calls_used": vlm.calls_used},
                )
            else:
                it.text = merge_ocr_and_vlm_text(it.text, verdict.visible_text)
                log(
                    "agent_read",
                    f"{span(it.start_s, it.end_s)} read by vision model: {verdict.reason}",
                    {
                        "start_s": it.start_s,
                        "end_s": it.end_s,
                        "words": len(words_of(it.text)),
                        "calls_used": vlm.calls_used,
                    },
                )

        elif task.kind == "compare_pair":
            ia, ib = task.pair_indices
            a, b = items[ia], items[ib]
            if a.dropped or b.dropped or a.kind != "slide" or b.kind != "slide":
                continue
            img_a = load_staged_png(a.frame_path)
            img_b = load_staged_png(b.frame_path)
            if img_a is None or img_b is None:
                continue
            spoken = spoken_between(speech, a.start_s, b.end_s, pad_s=0.5)
            verdict = vlm.compare_transition(img_a, img_b, spoken=spoken)
            completed += 1
            if progress is not None:
                progress(min(1.0, completed / max(1, planned)))
            if verdict is None:
                continue
            if verdict.decision == "merge_into_later":
                log(
                    "agent_join",
                    f"{span(a.start_s, a.end_s)} joined to the picture after it by vision model: {verdict.reason}",
                    {"start_s": a.start_s, "end_s": a.end_s, "next_start_s": b.start_s, "calls_used": vlm.calls_used},
                )
                b.start_s = a.start_s
                a.dropped = True
            else:
                log(
                    "agent_keep_both",
                    f"{span(a.start_s, b.end_s)} kept as separate states by vision model: {verdict.reason}",
                    {"start_s": a.start_s, "next_start_s": b.start_s, "calls_used": vlm.calls_used},
                )

    if progress is not None:
        progress(1.0)

    if rescued:
        for r in rescued:
            for it in items:
                if it.dropped:
                    continue
                eff_seen = it.seen_end_s if it.seen_end_s is not None else it.end_s
                if it.start_s < r.start_s < it.end_s and r.start_s >= eff_seen - 0.1:
                    it.end_s = r.start_s

    combined = [it for it in [*items, *rescued] if not it.dropped]
    combined.sort(key=lambda it: (it.start_s, it.end_s))
    return resolve_non_overlapping(combined, duration_s)


def resolve_non_overlapping(items: list[StagedItem], duration_s: float) -> list[StagedItem]:
    """Ensure strict chronological order and non-overlapping `[start_s, end_s]` within `[0, duration_s]`."""
    out: list[StagedItem] = []
    cursor = 0.0
    for it in items:
        s0 = max(cursor, max(0.0, float(it.start_s)))
        s1 = min(float(duration_s), float(it.end_s)) if duration_s > 0 else float(it.end_s)
        if s1 - s0 < 0.05:
            continue
        it.start_s, it.end_s = s0, s1
        out.append(it)
        cursor = s1
    return out
