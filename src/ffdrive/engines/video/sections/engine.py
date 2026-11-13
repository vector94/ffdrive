"""Sections video engine orchestrator: timeline -> visual sections -> slide areas -> builds -> broadcast cards."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np

from ffdrive.core.readable import span
from ffdrive.core.words import words_of
from ffdrive.engines.ocr.interface import OcrEngine
from ffdrive.engines.video.interface import Log, Progress, Shown, VideoCapture
from ffdrive.engines.video.sections.area import (
    SectionArea,
    compute_ssim,
    is_blank,
    locate_section_area,
    monotonic_edge_inclusion,
    prepare_slide_crop,
    remove_black_borders,
    split_static_by_structural_edges,
)
from ffdrive.engines.video.sections.builds import consolidate_spans
from ffdrive.engines.video.sections.detectors import (
    batch_polarity_read,
    extract_camera_overlay_cards,
)
from ffdrive.engines.video.sections.dynamic import (
    analyze_dynamic_segment,
    emit_demo_or_speaker,
    is_live_speaker_shot,
)
from ffdrive.engines.video.sections.session import (
    TIMELINE_FPS,
    TIMELINE_STEP_S,
    VideoSession,
    decode_timeline_640,
    refine_boundary_pts,
)
from ffdrive.engines.video.sections.stretches import (
    FrameStash,
    SpanCandidate,
    extract_settled_stretches,
    is_continuous_interaction_gap,
    make_candidate,
    recover_gap_subholds,
    select_sharpest_timestamp,
)
from ffdrive.engines.video.sections.timeline import (
    TimelineTensors,
    compute_motion_share,
    compute_timeline_tensors,
    decode_regimes_viterbi,
)


class _MonotonicProgress:
    """Clamps progress fractions to `[0.0, 1.0]` so reported progress never moves backwards."""

    def __init__(self, progress: Progress):
        self._progress = progress
        self._last = 0.0

    def __call__(self, fraction: float, detail: str) -> None:
        clamped = min(1.0, max(self._last, float(fraction)))
        self._last = clamped
        self._progress(clamped, detail)


class SectionsEngine:
    def __init__(self, *, min_stretch_s: float = 3.0):
        self.min_stretch_s = min_stretch_s

    def capture(self, video: Path, *, duration_s: float, work: Path, ocr: OcrEngine,
                progress: Progress, log: Log) -> VideoCapture:
        tell = _MonotonicProgress(progress)
        tell(0.0, "finding the slide area")
        session = VideoSession(video)
        stash = FrameStash(work)
        try:
            orig_w, orig_h = session.width, session.height
            eff_dur = max(float(duration_s), session.stream_duration_s) if duration_s > 0.0 else session.duration_s

            tell(0.03, "scanning the timeline")
            frames, _, _ = decode_timeline_640(
                video, orig_w, orig_h, eff_dur, fps=TIMELINE_FPS,
                stream_index=session.stream_index, expected_video_s=session.stream_duration_s,
            )
            tell(0.08, "measuring visual changes")
            tt = compute_timeline_tensors(frames, keyframe_pts=session.keyframe_pts)
            tell(0.14, "finding visual sections")
            regime_runs = decode_regimes_viterbi(tt)

            logged_areas: list[tuple[SectionArea, float, float]] = []
            collected: list[SpanCandidate] = []
            pending_slides: list[tuple[int, np.ndarray, np.ndarray]] = []

            n_regimes = max(1, len(regime_runs))
            for r_idx, (f0, f1, regime) in enumerate(regime_runs):
                tell(0.15 + 0.35 * (r_idx / n_regimes), "finding where the slides change")
                m_b0 = _boundary_mask(tt, f0)
                m_b1 = _boundary_mask(tt, f1)
                seg_start = (0.0 if r_idx == 0 else refine_boundary_pts(
                    session, f0 * TIMELINE_STEP_S, m_b0, tt.tw, tt.th, tt.thresh,
                    px_delta=tt.px_delta, max_end_s=eff_dur,
                ))
                seg_end = (eff_dur if r_idx == len(regime_runs) - 1 else refine_boundary_pts(
                    session, f1 * TIMELINE_STEP_S, m_b1, tt.tw, tt.th, tt.thresh,
                    px_delta=tt.px_delta, max_end_s=eff_dur,
                ))
                if seg_end - seg_start < 0.4:
                    continue

                if regime == "blank":
                    collected.append(SpanCandidate("blank", seg_start, seg_end, (0, 0, orig_w, orig_h)))
                elif regime == "dynamic":
                    collected.extend(analyze_dynamic_segment(
                        session, tt, stash, ocr, f0, f1, seg_start, seg_end, self.min_stretch_s,
                    ))
                else:
                    _capture_static_section(
                        session, tt, stash, ocr, f0, f1, seg_start, seg_end, eff_dur,
                        self.min_stretch_s, r_idx, n_regimes, tell,
                        logged_areas, collected, pending_slides,
                    )

            # Short-clip / single-frame fallback (< min_stretch_s)
            if not collected and eff_dur < self.min_stretch_s:
                fallback_fr = session.frame_at(min(0.1, max(0.0, eff_dur * 0.5)))
                if fallback_fr is None:
                    fallback_fr = session.frame_at(0.0)
                fb_end = max(0.04, eff_dur)
                if fallback_fr is None or is_blank(fallback_fr):
                    collected.append(SpanCandidate("blank", 0.0, fb_end, (0, 0, orig_w, orig_h)))
                else:
                    clean_fb = remove_black_borders(fallback_fr)
                    pending_slides.append((len(collected), clean_fb, clean_fb))
                    collected.append(make_candidate(stash, "slide", 0.0, fb_end, (0, 0, orig_w, orig_h), clean_fb, ""))

            _log_areas(log, logged_areas, orig_w, orig_h, eff_dur)

            # 1. Read candidate slides in parallel (with overlays masked), then reclassify live speaker shots
            tell(0.52, "reading candidate slides")
            if pending_slides:
                slide_texts = batch_polarity_read(ocr, [c_ocr for _, _, c_ocr in pending_slides])
                tell(0.55, "checking speaker shots")
                for (sp_i, clean_img, _), txt in zip(pending_slides, slide_texts):
                    sp = collected[sp_i]
                    sp.text = txt
                    if len(words_of(txt)) <= 5 and is_live_speaker_shot(
                        session, clean_img, txt, sp.start_s, sp.end_s, sp.crop_box
                    ):
                        sp.kind = "camera_people"
                        sp.text = ""
                del pending_slides[:]

            # 2. Merge adjacent blank spans before consolidation so a single blank interval is logged once
            merged_blanks: list[SpanCandidate] = []
            for sp in collected:
                if merged_blanks and merged_blanks[-1].kind == "blank" and sp.kind == "blank" and (
                    sp.start_s - merged_blanks[-1].end_s <= 0.6
                ):
                    merged_blanks[-1].end_s = max(merged_blanks[-1].end_s, sp.end_s)
                else:
                    merged_blanks.append(sp)

            # 3. Bridge brief occlusions, deduplicate adjacent identical slides, and join progressive builds
            join_events: list[tuple[float, float, float]] = []
            tell(0.57, "joining build steps")
            consolidated = consolidate_spans(
                merged_blanks,
                on_join=lambda earlier, later: join_events.append((earlier.start_s, earlier.end_s, later.start_s)),
            )

            # 4. In camera-dominated talks, reclassify low-word motion spans into speaker shots, then merge camera runs
            slide_dur = sum(s.end_s - s.start_s for s in consolidated if s.kind == "slide")
            emb_or_demo_dur = sum(
                s.end_s - s.start_s for s in consolidated if s.kind in ("slide_with_motion", "motion_demo")
            )
            cam_dur = sum(s.end_s - s.start_s for s in consolidated if s.kind == "camera_people")
            total_words = sum(len(words_of(s.text)) for s in consolidated)
            if (cam_dur > 0.0 and slide_dur < 0.15 * eff_dur
                    and (cam_dur + emb_or_demo_dur) >= 0.65 * eff_dur and total_words < 40):
                for sp in consolidated:
                    if sp.kind == "motion_demo" and len(words_of(sp.text)) < 3:
                        sp.kind = "camera_people"
                        sp.text = ""

            unified: list[SpanCandidate] = []
            for sp in consolidated:
                if unified and unified[-1].kind == "camera_people" and sp.kind == "camera_people" and (
                    sp.start_s - unified[-1].end_s <= 0.6
                ):
                    unified[-1].end_s = max(unified[-1].end_s, sp.end_s)
                else:
                    unified.append(sp)

            # 5. Extract persistent broadcast lower-thirds / KPI cards across finalized camera spans
            tell(0.59, "checking camera overlays")
            final_spans: list[SpanCandidate] = []
            for sp in unified:
                cards = extract_camera_overlay_cards(session, tt, sp.start_s, sp.end_s, ocr) if sp.kind == "camera_people" else []
                if not cards:
                    final_spans.append(sp)
                    continue
                cursor = sp.start_s
                for c_start, c_end, card_crop, card_txt in cards:
                    c_s = max(cursor, sp.start_s, c_start)
                    c_e = min(sp.end_s, c_end)
                    if c_e - c_s < 1.0:
                        continue
                    if c_s - cursor >= 0.5:
                        final_spans.append(_speaker_subspan(session, stash, sp, cursor, c_s))
                    final_spans.append(make_candidate(stash, "slide", c_s, c_e, sp.crop_box, card_crop, card_txt))
                    cursor = c_e
                if sp.end_s - cursor >= 0.5:
                    final_spans.append(_speaker_subspan(session, stash, sp, cursor, sp.end_s))

            # 6. Compute motion_share after all speaker shots and broadcast cards are finalized
            speaker_intervals = [(s.start_s, s.end_s) for s in final_spans if s.kind == "camera_people"]
            m_share = compute_motion_share(tt, eff_dur, speaker_intervals)

            log("stretches", f"{len(collected)} stretches of unchanging picture", {"stretches": len(collected)})
        except BaseException:
            stash.cleanup()
            raise

        return VideoCapture(
            motion_share=m_share,
            shown=_yield_shown(final_spans, join_events, stash, float(duration_s) if duration_s > 0 else eff_dur, tell, log),
        )


def _boundary_mask(tt: TimelineTensors, idx: int) -> np.ndarray:
    last = len(tt.overlay_mask) - 1
    a = tt.overlay_mask[min(last, max(0, idx - 1))]
    b = tt.overlay_mask[min(last, max(0, idx))]
    return (a & b) | tt.caption_band_mask


def _capture_static_section(
    session: VideoSession, tt: TimelineTensors, stash: FrameStash, ocr: OcrEngine,
    f0: int, f1: int, seg_start: float, seg_end: float, eff_dur: float,
    min_stretch_s: float, r_idx: int, n_regimes: int, tell: _MonotonicProgress,
    logged_areas: list[tuple[SectionArea, float, float]],
    collected: list[SpanCandidate],
    pending_slides: list[tuple[int, np.ndarray, np.ndarray]],
) -> None:
    """Locate each chrome-layout area inside a static section and capture its settled stretches and demo gaps."""
    orig_w, orig_h = session.width, session.height
    gh, gw = tt.overlay_mask.shape[1], tt.overlay_mask.shape[2]
    chrome_subs = split_static_by_structural_edges(tt.frames, tt.blank_step, f0, f1)

    for cs_idx, (sf0, sf1) in enumerate(chrome_subs):
        sub_start = seg_start if cs_idx == 0 else refine_boundary_pts(
            session, sf0 * TIMELINE_STEP_S, _boundary_mask(tt, sf0), tt.tw, tt.th, tt.thresh,
            px_delta=tt.px_delta, max_end_s=eff_dur,
        )
        sub_end = seg_end if cs_idx == len(chrome_subs) - 1 else refine_boundary_pts(
            session, sf1 * TIMELINE_STEP_S, _boundary_mask(tt, sf1), tt.tw, tt.th, tt.thresh,
            px_delta=tt.px_delta, max_end_s=eff_dur,
        )
        if sub_end - sub_start < 0.5:
            continue

        non_stat = ((tt.overlay_mask[sf0:sf1].mean(axis=0) >= 0.25) | tt.caption_band_mask
                    if (sf1 - sf0) >= 4 else tt.caption_band_mask)
        sec_area = locate_section_area(tt, orig_w, orig_h, sf0, sf1, non_static_cells=non_stat)
        if logged_areas and sec_area.box == logged_areas[-1][0].box:
            logged_areas[-1] = (logged_areas[-1][0], logged_areas[-1][1], sub_end)
        else:
            logged_areas.append((sec_area, sub_start, sub_end))
        cbox = sec_area.box

        cx0, cy0 = int(cbox[0] * gw / orig_w), int(cbox[1] * gh / orig_h)
        cx1 = max(cx0 + 1, int(round(cbox[2] * gw / orig_w)))
        cy1 = max(cy0 + 1, int(round(cbox[3] * gh / orig_h)))
        outside_crop = np.ones((gh, gw), dtype=bool)
        outside_crop[cy0:cy1, cx0:cx1] = False

        stretches = extract_settled_stretches(session, tt, sf0, sf1, sub_start, sub_end, outside_crop, min_stretch_s)
        x0, y0, x1, y1 = cbox
        crop_non_stat = None
        if non_stat.any():
            non_stat_dil = cv2.dilate(non_stat.astype(np.uint8), np.ones((3, 3), np.uint8))
            crop_non_stat = cv2.resize(non_stat_dil, (orig_w, orig_h), interpolation=cv2.INTER_NEAREST)[y0:y1, x0:x1] > 0

        def emit_slide(s0: float, s1: float, raw_crop: np.ndarray) -> None:
            clean, clean_ocr, static_mask = prepare_slide_crop(raw_crop, crop_non_stat)
            pending_slides.append((len(collected), clean, clean_ocr))
            collected.append(make_candidate(stash, "slide", s0, s1, cbox, clean, "", static_mask))

        prev_stretch_end = sub_start
        prev_slide_crop: np.ndarray | None = None

        for st_idx, (st_s, en_s, seen_s) in enumerate(stretches, start=1):
            tell(0.15 + 0.35 * ((r_idx + st_idx / max(1, len(stretches))) / n_regimes),
                 "finding where the slides change")
            if en_s - st_s < 0.4:
                prev_stretch_end = en_s
                continue

            if (seen_s - st_s) < 1.5 and (en_s - seen_s) >= 3.5:
                fa_u = session.frame_at(min(en_s - 0.2, st_s + 0.6))
                fm_u = session.frame_at((st_s + en_s) * 0.5)
                fb_u = session.frame_at(max(st_s + 0.2, en_s - 0.8))
                if fa_u is not None and fm_u is not None and fb_u is not None:
                    ca_u, cm_u, cb_u = fa_u[y0:y1, x0:x1], fm_u[y0:y1, x0:x1], fb_u[y0:y1, x0:x1]
                    ok_m, cont_m = monotonic_edge_inclusion(ca_u, cb_u)
                    if (compute_ssim(ca_u, cb_u) < 0.91
                            and min(compute_ssim(ca_u, cm_u), compute_ssim(cm_u, cb_u)) < 0.92
                            and not ok_m and cont_m < 0.88):
                        if is_continuous_interaction_gap(tt, st_s, en_s, outside_crop):
                            demo_s = (prev_stretch_end
                                      if st_s - prev_stretch_end >= 2.2
                                      and is_continuous_interaction_gap(tt, prev_stretch_end, st_s, outside_crop)
                                      else st_s)
                            collected.append(emit_demo_or_speaker(session, stash, demo_s, en_s, cbox, ocr))
                        prev_stretch_end = en_s
                        prev_slide_crop = None
                        continue

            eff_seen_s = seen_s
            if (seen_s - st_s) < 1.5 and (en_s - st_s) >= 4.0:
                fa_chk = session.frame_at(st_s + 0.8)
                fm_chk = session.frame_at((st_s + en_s) * 0.5)
                if (fa_chk is not None and fm_chk is not None
                        and compute_ssim(fa_chk[y0:y1, x0:x1], fm_chk[y0:y1, x0:x1]) >= 0.92):
                    eff_seen_s = (st_s + en_s) * 0.5

            cap_t = select_sharpest_timestamp(tt, st_s, eff_seen_s, en_s)
            full_bgr = session.frame_at(cap_t)
            if full_bgr is None:
                prev_stretch_end = en_s
                continue
            cropped = full_bgr[y0:y1, x0:x1].copy()

            gap_dur = st_s - prev_stretch_end
            if gap_dur >= 2.2 and not is_blank(cropped):
                should_emit_demo = False
                if prev_slide_crop is not None:
                    gap_ssim = compute_ssim(prev_slide_crop, cropped)
                    ok_build, edge_cont = monotonic_edge_inclusion(prev_slide_crop, cropped)
                    if edge_cont >= 0.95 or (gap_ssim >= 0.985 and gap_dur > 5.5):
                        st_s = prev_stretch_end
                    elif gap_ssim < 0.93 and not ok_build and edge_cont < 0.92:
                        if is_continuous_interaction_gap(tt, prev_stretch_end, st_s, outside_crop):
                            fm_g = session.frame_at((prev_stretch_end + st_s) * 0.5)
                            if fm_g is not None and not _is_linear_dissolve_frame(
                                prev_slide_crop, cropped, fm_g[y0:y1, x0:x1]
                            ):
                                should_emit_demo = True
                else:
                    should_emit_demo = is_continuous_interaction_gap(tt, prev_stretch_end, st_s, outside_crop)

                if should_emit_demo:
                    collected.append(emit_demo_or_speaker(session, stash, prev_stretch_end, st_s, cbox, ocr))
                elif st_s - prev_stretch_end >= 4.5 and min_stretch_s > 2.0 and prev_slide_crop is not None:
                    for hs, he, hseen in recover_gap_subholds(session, tt, prev_stretch_end, st_s, outside_crop, 2.0):
                        h_bgr = session.frame_at(select_sharpest_timestamp(tt, hs, hseen, he))
                        if h_bgr is not None:
                            h_crop = h_bgr[y0:y1, x0:x1].copy()
                            if not is_blank(h_crop):
                                emit_slide(hs, he, h_crop)

            if is_blank(cropped):
                collected.append(SpanCandidate("blank", st_s, en_s, cbox))
                prev_stretch_end = en_s
                prev_slide_crop = None
                continue

            emit_slide(st_s, en_s, cropped)
            prev_slide_crop = cropped
            prev_stretch_end = en_s

        if sub_end - prev_stretch_end >= 2.2 and is_continuous_interaction_gap(
            tt, prev_stretch_end, sub_end, outside_crop
        ):
            collected.append(emit_demo_or_speaker(session, stash, prev_stretch_end, sub_end, cbox, ocr))


def _is_linear_dissolve_frame(prev_bgr: np.ndarray, next_bgr: np.ndarray, mid_bgr: np.ndarray) -> bool:
    """Whether `mid_bgr` stays inside the pixel envelope `[min(prev, next) - 24, max(prev, next) + 24]` (a cross-fade)."""
    ga = cv2.resize(cv2.cvtColor(prev_bgr, cv2.COLOR_BGR2GRAY), (640, 360), interpolation=cv2.INTER_AREA).astype(np.int16)
    gb = cv2.resize(cv2.cvtColor(next_bgr, cv2.COLOR_BGR2GRAY), (640, 360), interpolation=cv2.INTER_AREA).astype(np.int16)
    gm = cv2.resize(cv2.cvtColor(mid_bgr, cv2.COLOR_BGR2GRAY), (640, 360), interpolation=cv2.INTER_AREA).astype(np.int16)
    lo_env = np.minimum(ga, gb) - 24
    hi_env = np.maximum(ga, gb) + 24
    return float(((gm < lo_env) | (gm > hi_env)).mean()) < 0.002


def _speaker_subspan(session: VideoSession, stash: FrameStash, parent: SpanCandidate,
                     start_s: float, end_s: float) -> SpanCandidate:
    spk_fr = session.frame_at((start_s + end_s) * 0.5)
    if spk_fr is not None:
        x0, y0, x1, y1 = parent.crop_box
        return make_candidate(
            stash, "camera_people", start_s, end_s, parent.crop_box, remove_black_borders(spk_fr[y0:y1, x0:x1]), ""
        )
    return replace(parent, start_s=start_s, end_s=end_s, text="")


def _log_areas(log: Log, logged_areas: list[tuple[SectionArea, float, float]],
               orig_w: int, orig_h: int, eff_dur: float) -> None:
    if not logged_areas:
        area = SectionArea((0, 0, orig_w, orig_h), "whole picture")
        log("area", _area_line(area), {"box": list(area.box), "how": area.how, "share": area.share})
        return
    if len(logged_areas) == 1:
        area = logged_areas[0][0]
        log("area", _area_line(area), {"box": list(area.box), "how": area.how, "share": area.share})
        return
    for area, a_start, a_end in logged_areas:
        log("area", f"{span(a_start, min(eff_dur, a_end))} {_area_line(area)}",
            {"start_s": float(a_start), "end_s": float(min(eff_dur, a_end)),
             "box": list(area.box), "how": area.how, "share": area.share})


def _yield_shown(spans: list[SpanCandidate], join_events: list[tuple[float, float, float]], stash: FrameStash,
                 duration_s: float, tell: _MonotonicProgress, log: Log) -> Iterator[Shown]:
    """Stream non-overlapping `Shown` pictures in chronological order, cleaning up `stash` afterwards."""
    try:
        sanitized = _sanitize_spans(spans, duration_s)
        total = len(sanitized)
        join_idx = 0
        for n, sp in enumerate(sanitized, start=1):
            tell(0.60 + 0.40 * (n / total), f"reading picture {n} of {total}")

            while join_idx < len(join_events) and join_events[join_idx][1] <= sp.end_s + 0.01:
                es, ee, ns = join_events[join_idx]
                log("joined", f"{span(es, ee)} joined to the picture after it: a build step of one slide",
                    {"start_s": float(es), "end_s": float(ee), "next_start_s": float(ns)})
                join_idx += 1

            if sp.kind == "blank":
                log("blank", f"{span(sp.start_s, sp.end_s)} dropped as a blank screen",
                    {"start_s": float(sp.start_s), "end_s": float(sp.end_s)})
                continue

            if sp.frame_path is None:
                continue

            picture = stash.load(sp.frame_path)
            if sp.kind == "camera_people":
                yield Shown(sp.start_s, sp.end_s, "speaker", picture)
            else:
                yield Shown(sp.start_s, sp.end_s, "slide", picture, sp.text)

        while join_idx < len(join_events):
            es, ee, ns = join_events[join_idx]
            log("joined", f"{span(es, ee)} joined to the picture after it: a build step of one slide",
                {"start_s": float(es), "end_s": float(ee), "next_start_s": float(ns)})
            join_idx += 1
        if total == 0:
            tell(1.0, "done")
    finally:
        stash.cleanup()


def _sanitize_spans(spans: list[SpanCandidate], duration_s: float) -> list[SpanCandidate]:
    """Ensure every span lies inside `[0, duration_s]` in strictly non-overlapping time order."""
    max_end = max(0.04, float(duration_s))
    ordered = sorted(spans, key=lambda s: (s.start_s, s.end_s))
    out: list[SpanCandidate] = []
    cursor = 0.0
    for sp in ordered:
        s0 = max(cursor, max(0.0, float(sp.start_s)))
        s1 = min(max_end, float(sp.end_s))
        if s1 - s0 < 0.03:
            continue
        sp.start_s = round(s0, 3)
        sp.end_s = round(s1, 3)
        if sp.end_s <= sp.start_s:
            continue
        out.append(sp)
        cursor = sp.end_s
    return out


def _area_line(area: SectionArea) -> str:
    x0, y0, x1, y1 = area.box
    where = f"slide area {x0}, {y0} to {x1}, {y1}"
    if area.how == "framed" and area.share is not None:
        return f"{where}: a framed rectangle holding {area.share:.0%} of the changes"
    if area.how == "framed":
        return f"{where}: a framed rectangle around the slide"
    if area.how == "groups":
        return f"{where}: around the changes, grown over the slide's background"
    return f"{where}: the whole picture, as almost nothing on it changes"
