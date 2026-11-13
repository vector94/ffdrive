"""Sections video engine orchestrator: timeline -> visual sections -> slide areas -> builds -> broadcast cards."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np

from ffdrive.core.models import Sentence
from ffdrive.core.readable import span
from ffdrive.core.words import numbers_conflict, same_words, words_of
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
from ffdrive.engines.video.sections.attention import (
    CorpusIdfModel,
    find_uncovered_brief_holds,
    should_rescue_hold_by_cross_attention,
)
from ffdrive.engines.video.sections.builds import consolidate_spans
from ffdrive.engines.video.sections.detectors import (
    batch_polarity_read,
    extract_camera_overlay_cards,
)
from ffdrive.engines.video.sections.dynamic import (
    analyze_dynamic_segment,
    emit_demo_or_speaker,
    is_live_closeup_frame,
    is_live_speaker_shot,
)
from ffdrive.engines.video.sections.session import (
    TIMELINE_FPS,
    VideoSession,
    cells_differ,
    refine_boundary_pts,
    stream_timeline_640,
)
from ffdrive.engines.video.sections.stretches import (
    FrameStash,
    SpanCandidate,
    blinking_cursor_mask,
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
    def __init__(
        self,
        *,
        timeline_fps: float = TIMELINE_FPS,
        timeline_width: int = 640,
        min_stretch_s: float = 3.0,
        min_subhold_s: float = 2.0,
        occlusion_bridge_s: float = 6.0,
        merge_builds: bool = True,
        use_attention: bool = True,
    ):
        self.timeline_fps = float(timeline_fps)
        self.timeline_width = int(timeline_width)
        self.min_stretch_s = float(min_stretch_s)
        self.min_subhold_s = float(min_subhold_s)
        self.occlusion_bridge_s = float(occlusion_bridge_s)
        self.merge_builds = bool(merge_builds)
        self.use_attention = bool(use_attention)

    def capture(self, video: Path, *, duration_s: float, work: Path, ocr: OcrEngine,
                progress: Progress, log: Log, speech: Sequence[Sentence] = ()) -> VideoCapture:
        tell = _MonotonicProgress(progress)
        tell(0.0, "finding the slide area")
        session = VideoSession(video)
        stash = FrameStash(work)
        try:
            orig_w, orig_h = session.width, session.height
            eff_dur = max(float(duration_s), session.stream_duration_s) if duration_s > 0.0 else session.duration_s

            tell(0.03, "scanning the timeline")
            with stream_timeline_640(
                video, orig_w, orig_h, eff_dur, work, fps=self.timeline_fps, max_dim=self.timeline_width,
                stream_index=session.stream_index, expected_video_s=session.stream_duration_s,
            ) as frames:
                tell(0.08, "measuring visual changes")
                tt = compute_timeline_tensors(
                    frames,
                    keyframe_pts=session.keyframe_pts,
                    fps=self.timeline_fps,
                    use_attention=self.use_attention,
                )
                tell(0.14, "finding visual sections")
                regime_runs = decode_regimes_viterbi(tt)

                logged_areas: list[tuple[SectionArea, float, float]] = []
                collected: list[SpanCandidate] = []
                pending_slides: list[tuple[int, Path, bool]] = []

                n_regimes = max(1, len(regime_runs))
                for r_idx, (f0, f1, regime) in enumerate(regime_runs):
                    tell(0.15 + 0.35 * (r_idx / n_regimes), "finding where the slides change")
                    m_b0 = _boundary_mask(tt, f0)
                    m_b1 = _boundary_mask(tt, f1)
                    seg_start = (0.0 if r_idx == 0 else refine_boundary_pts(
                        session, f0 * tt.step_s, m_b0, tt.tw, tt.th, tt.thresh,
                        px_delta=tt.px_delta, max_end_s=eff_dur, step_s=tt.step_s,
                    ))
                    seg_end = (eff_dur if r_idx == len(regime_runs) - 1 else refine_boundary_pts(
                        session, f1 * tt.step_s, m_b1, tt.tw, tt.th, tt.thresh,
                        px_delta=tt.px_delta, max_end_s=eff_dur, step_s=tt.step_s,
                    ))
                    if seg_end - seg_start < 0.4:
                        continue

                    if regime == "blank":
                        collected.append(SpanCandidate("blank", seg_start, seg_end, (0, 0, orig_w, orig_h)))
                    elif regime == "dynamic":
                        collected.extend(analyze_dynamic_segment(
                            session, tt, stash, ocr, f0, f1, seg_start, seg_end,
                            self.min_stretch_s, self.min_subhold_s,
                        ))
                    else:
                        _capture_static_section(
                            session, tt, stash, ocr, f0, f1, seg_start, seg_end, eff_dur,
                            self.min_stretch_s, self.min_subhold_s, r_idx, n_regimes, tell,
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
                        cand_fb = make_candidate(stash, "slide", 0.0, fb_end, (0, 0, orig_w, orig_h), clean_fb, "")
                        if cand_fb.frame_path is not None:
                            pending_slides.append((len(collected), cand_fb.frame_path, False))
                        collected.append(cand_fb)

                _log_areas(log, logged_areas, orig_w, orig_h, eff_dur)

                # 1. Read candidate slides in bounded batches (zero full-res accumulation), then check speaker shots
                tell(0.52, "reading candidate slides")
                if pending_slides:
                    for b0 in range(0, len(pending_slides), 16):
                        batch = pending_slides[b0 : b0 + 16]
                        ocr_imgs = [stash.load_ocr(ocr_p) for _, ocr_p, _ in batch]
                        slide_texts = batch_polarity_read(ocr, ocr_imgs)
                        del ocr_imgs
                        for (sp_i, ocr_p, is_tmp), txt in zip(batch, slide_texts):
                            if is_tmp:
                                ocr_p.unlink(missing_ok=True)
                            sp = collected[sp_i]
                            sp.text = txt
                            if len(words_of(txt)) <= 5 and sp.frame_path is not None:
                                clean_img = stash.load_ocr(sp.frame_path)
                                if is_live_speaker_shot(session, clean_img, txt, sp.start_s, sp.end_s, sp.crop_box):
                                    sp.kind = "camera_people"
                                    sp.text = ""
                    tell(0.55, "checking speaker shots")
                    del pending_slides[:]

                # 1b. Speech-to-screen cross-attention: rescue brief settled holds grounded by spoken sentences
                if self.use_attention and speech and self.min_stretch_s > 1.3:
                    tell(0.56, "aligning speech with candidate slides")
                    _rescue_spoken_holds_via_cross_attention(
                        session, tt, stash, ocr, collected, logged_areas, speech, self.min_stretch_s, eff_dur, log
                    )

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
                    occlusion_bridge_s=self.occlusion_bridge_s,
                    merge_builds=self.merge_builds,
                    speech=speech,
                    use_attention=self.use_attention,
                )

                # 4. Merge adjacent verified camera runs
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
                for idx_u, sp in enumerate(unified):
                    cards = (extract_camera_overlay_cards(session, tt, sp.start_s, sp.end_s, ocr)
                             if sp.kind == "camera_people" else [])
                    if cards:
                        neighbor_words: set[str] = set()
                        for nb_idx in (idx_u - 1, idx_u + 1):
                            if 0 <= nb_idx < len(unified) and unified[nb_idx].kind in ("slide", "slide_with_motion"):
                                neighbor_words.update(words_of(unified[nb_idx].text))
                        if neighbor_words:
                            cards = [
                                c for c in cards
                                if len(cw := set(words_of(c[3]))) > 0
                                and len(cw & neighbor_words) / len(cw) < 0.60
                            ]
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
    min_stretch_s: float, min_subhold_s: float, r_idx: int, n_regimes: int, tell: _MonotonicProgress,
    logged_areas: list[tuple[SectionArea, float, float]],
    collected: list[SpanCandidate],
    pending_slides: list[tuple[int, Path, bool]],
) -> None:
    """Locate each chrome-layout area inside a static section and capture its settled stretches and demo gaps."""
    orig_w, orig_h = session.width, session.height
    gh, gw = tt.overlay_mask.shape[1], tt.overlay_mask.shape[2]
    n_tf = len(tt.frames)
    chrome_subs = split_static_by_structural_edges(tt.frames, tt.blank_step, f0, f1, fps=tt.fps)

    for cs_idx, (sf0, sf1) in enumerate(chrome_subs):
        sub_start = seg_start if cs_idx == 0 else refine_boundary_pts(
            session, sf0 * tt.step_s, _boundary_mask(tt, sf0), tt.tw, tt.th, tt.thresh,
            px_delta=tt.px_delta, max_end_s=eff_dur, step_s=tt.step_s,
        )
        sub_end = seg_end if cs_idx == len(chrome_subs) - 1 else refine_boundary_pts(
            session, sf1 * tt.step_s, _boundary_mask(tt, sf1), tt.tw, tt.th, tt.thresh,
            px_delta=tt.px_delta, max_end_s=eff_dur, step_s=tt.step_s,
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
        outside_crop = outside_crop | blinking_cursor_mask(tt, sf0, sf1, outside_crop)

        tx0 = max(0, min(tt.tw - 1, int(round(cbox[0] * tt.tw / orig_w))))
        ty0 = max(0, min(tt.th - 1, int(round(cbox[1] * tt.th / orig_h))))
        tx1 = max(tx0 + 1, min(tt.tw, int(round(cbox[2] * tt.tw / orig_w))))
        ty1 = max(ty0 + 1, min(tt.th, int(round(cbox[3] * tt.th / orig_h))))

        def tl_crop_at(ts_val: float) -> np.ndarray:
            fi = max(0, min(n_tf - 1, int(round(ts_val * tt.fps))))
            return tt.frames[fi][ty0:ty1, tx0:tx1]

        stretches = extract_settled_stretches(session, tt, sf0, sf1, sub_start, sub_end, outside_crop, min_stretch_s)
        x0, y0, x1, y1 = cbox
        crop_non_stat = None
        if non_stat.any():
            non_stat_dil = cv2.dilate(non_stat.astype(np.uint8), np.ones((3, 3), np.uint8))
            crop_non_stat = cv2.resize(non_stat_dil, (orig_w, orig_h), interpolation=cv2.INTER_NEAREST)[y0:y1, x0:x1] > 0

        def emit_slide(s0: float, s1: float, raw_crop: np.ndarray) -> None:
            clean, clean_ocr, static_mask = prepare_slide_crop(raw_crop, crop_non_stat)
            cand = make_candidate(stash, "slide", s0, s1, cbox, clean, "", static_mask)
            if cand.frame_path is not None:
                if clean_ocr is clean:
                    pending_slides.append((len(collected), cand.frame_path, False))
                else:
                    pending_slides.append((len(collected), stash.save_temp_ocr(clean_ocr), True))
            collected.append(cand)

        def emit_gap_holds_or_demo(g0: float, g1: float, is_demo: bool, *, tail_build_only: bool = False) -> bool:
            gdur = g1 - g0
            eff_hold = min(min_subhold_s, 1.5) if (tail_build_only and min_stretch_s > 1.5) else min_subhold_s
            min_gap_req = max(2.2, eff_hold + 0.5) if (is_demo or tail_build_only) else max(2.5, 2.0 * min_subhold_s + 0.5)
            if min_stretch_s > eff_hold and gdur >= min_gap_req:
                holds = recover_gap_subholds(session, tt, g0, g1, outside_crop, eff_hold)
                hold_cov = sum(he - hs for hs, he, _ in holds) / max(0.1, gdur)
                if holds and (not is_demo or hold_cov >= 0.45 or tail_build_only):
                    cand_holds: list[tuple[float, float, np.ndarray]] = []
                    for hs, he, hseen in holds:
                        h_bgr = session.frame_at(select_sharpest_timestamp(tt, hs, hseen, he))
                        if h_bgr is None:
                            continue
                        h_crop = h_bgr[y0:y1, x0:x1].copy()
                        if is_blank(h_crop):
                            continue
                        if tail_build_only:
                            if prev_slide_crop is None:
                                continue
                            ok_tb, cont_tb = monotonic_edge_inclusion(prev_slide_crop, h_crop)
                            if not (ok_tb and cont_tb >= 0.90):
                                continue
                        cand_holds.append((hs, he, h_crop))
                    if cand_holds:
                        cur_g = g0
                        for hs, he, h_crop in cand_holds:
                            if is_demo and hs - cur_g >= 3.0 and is_continuous_interaction_gap(tt, cur_g, hs, outside_crop):
                                collected.append(emit_demo_or_speaker(session, stash, cur_g, hs, cbox, ocr))
                            emit_slide(hs, he, h_crop)
                            cur_g = he
                        if is_demo and g1 - cur_g >= 3.0 and is_continuous_interaction_gap(tt, cur_g, g1, outside_crop):
                            collected.append(emit_demo_or_speaker(session, stash, cur_g, g1, cbox, ocr))
                        return True
            if is_demo:
                collected.append(emit_demo_or_speaker(session, stash, g0, g1, cbox, ocr))
                return True
            return False

        sub_collected_start = len(collected)
        prev_stretch_end = sub_start
        prev_slide_crop: np.ndarray | None = None

        for st_idx, (st_s, en_s, seen_s) in enumerate(stretches, start=1):
            tell(0.15 + 0.35 * ((r_idx + st_idx / max(1, len(stretches))) / n_regimes),
                 "finding where the slides change")
            if en_s - st_s < 0.4:
                prev_stretch_end = en_s
                continue

            if (seen_s - st_s) < 1.5 and (en_s - seen_s) >= 3.5:
                ca_u = tl_crop_at(min(en_s - 0.2, st_s + 0.6))
                cm_u = tl_crop_at((st_s + en_s) * 0.5)
                cb_u = tl_crop_at(max(st_s + 0.2, en_s - 0.8))
                ok_m, cont_m = monotonic_edge_inclusion(ca_u, cb_u)
                if (compute_ssim(ca_u, cb_u) < 0.91
                        and min(compute_ssim(ca_u, cm_u), compute_ssim(cm_u, cb_u)) < 0.92
                        and not ok_m and cont_m < 0.88):
                    if is_continuous_interaction_gap(tt, st_s, en_s, outside_crop):
                        demo_s = (prev_stretch_end
                                  if st_s - prev_stretch_end >= 2.2
                                  and is_continuous_interaction_gap(tt, prev_stretch_end, st_s, outside_crop)
                                  else st_s)
                        emit_gap_holds_or_demo(demo_s, en_s, True)
                    prev_stretch_end = en_s
                    prev_slide_crop = None
                    continue

            eff_seen_s = seen_s
            if (seen_s - st_s) < 1.5 and (en_s - st_s) >= 4.0:
                if compute_ssim(tl_crop_at(st_s + 0.8), tl_crop_at((st_s + en_s) * 0.5)) >= 0.92:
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

                if st_s - prev_stretch_end >= 2.2:
                    emit_gap_holds_or_demo(prev_stretch_end, st_s, should_emit_demo)

            if is_blank(cropped):
                collected.append(SpanCandidate("blank", st_s, en_s, cbox))
                prev_stretch_end = en_s
                prev_slide_crop = None
                continue

            if is_live_closeup_frame(tt, cap_t):
                collected.append(
                    make_candidate(
                        stash, "camera_people", st_s, en_s, (0, 0, orig_w, orig_h), remove_black_borders(full_bgr), ""
                    )
                )
                prev_stretch_end = en_s
                prev_slide_crop = None
                continue

            emit_slide(st_s, en_s, cropped)
            prev_slide_crop = cropped
            prev_stretch_end = en_s

        if sub_end - prev_stretch_end >= 2.2:
            tail_demo = is_continuous_interaction_gap(tt, prev_stretch_end, sub_end, outside_crop)
            if not emit_gap_holds_or_demo(prev_stretch_end, sub_end, tail_demo, tail_build_only=True):
                if len(collected) > sub_collected_start and collected[-1].end_s == prev_stretch_end:
                    collected[-1].end_s = sub_end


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


def _rescue_spoken_holds_via_cross_attention(
    session: VideoSession,
    tt: TimelineTensors,
    stash: FrameStash,
    ocr: OcrEngine,
    collected: list[SpanCandidate],
    logged_areas: list[tuple[SectionArea, float, float]],
    speech: Sequence[Sentence],
    min_stretch_s: float,
    eff_dur: float,
    log: Log,
) -> None:
    """Inspect brief settled holds (`1.25s..min_stretch_s`) and rescue those grounded by dustbin/differential cross-attention."""
    brief_holds = find_uncovered_brief_holds(
        tt, collected, speech, min_hold_s=1.25, max_hold_s=min_stretch_s
    )
    if not brief_holds:
        return

    orig_w, orig_h = session.width, session.height
    staged: list[tuple[float, float, tuple[int, int, int, int], np.ndarray, np.ndarray, np.ndarray | None]] = []
    for bh in brief_holds:
        mid_t = 0.5 * (bh.start_s + bh.end_s)
        cbox = (0, 0, orig_w, orig_h)
        for sec_area, a0, a1 in logged_areas:
            if a0 - 0.5 <= mid_t <= a1 + 0.5:
                cbox = sec_area.box
                break
        cap_t = select_sharpest_timestamp(tt, bh.start_s, bh.seen_s, bh.end_s)
        if is_live_closeup_frame(tt, cap_t):
            continue
        full_bgr = session.frame_at(cap_t)
        if full_bgr is None:
            continue
        x0, y0, x1, y1 = cbox
        cropped = full_bgr[y0:y1, x0:x1].copy()
        if is_blank(cropped):
            continue

        i_start = max(0, min(len(tt.frames) - 1, int(round(bh.start_s * tt.fps))))
        r_start = refine_boundary_pts(
            session, bh.start_s, _boundary_mask(tt, i_start), tt.tw, tt.th, tt.thresh,
            px_delta=tt.px_delta, max_end_s=eff_dur, step_s=tt.step_s,
        )
        if int(round(bh.seen_s * tt.fps)) >= tt.cell_score.shape[0]:
            r_end = eff_dur
        else:
            i_end = max(i_start + 1, min(len(tt.frames) - 1, int(round(bh.seen_s * tt.fps)) + 1))
            r_end = refine_boundary_pts(
                session, min(eff_dur, i_end * tt.step_s), _boundary_mask(tt, i_end), tt.tw, tt.th, tt.thresh,
                direction="exit", px_delta=tt.px_delta, max_end_s=eff_dur, step_s=tt.step_s,
            )
        if r_end <= r_start + 0.1:
            r_start, r_end = bh.start_s, min(eff_dur, bh.end_s)
        if r_end - r_start < 1.20:
            continue

        clean, clean_ocr, static_mask = prepare_slide_crop(cropped, None)
        staged.append((r_start, r_end, cbox, clean, clean_ocr, static_mask))

    if not staged:
        return

    texts = batch_polarity_read(ocr, [item[4] for item in staged])
    corpus_model = CorpusIdfModel.fit(
        [s.text for s in speech],
        [*[sp.text for sp in collected if sp.text.strip()], *[t for t in texts if t.strip()]],
    )

    for (r_start, r_end, cbox, clean, _clean_ocr, static_mask), txt in zip(staged, texts):
        if len(words_of(txt)) <= 5 and is_live_speaker_shot(session, clean, txt, r_start, r_end, cbox):
            continue

        enclosing = [
            sp for sp in collected
            if sp.kind not in ("blank", "camera_people")
            and min(sp.end_s, r_end) - max(sp.start_s, r_start) > 0.05
        ]
        neighbors = sorted(
            (sp for sp in collected if sp.kind in ("slide", "slide_with_motion", "motion_demo") and sp.thumb_bgr is not None),
            key=lambda sp: 0.0 if (sp.start_s <= r_end and sp.end_s >= r_start) else min(abs(sp.end_s - r_start), abs(sp.start_s - r_end)),
        )[:2]

        thumb_h = cv2.resize(clean, (320, 180), interpolation=cv2.INTER_AREA)
        if any(
            nb.thumb_bgr is not None
            and compute_ssim(nb.thumb_bgr, thumb_h) >= 0.985
            and same_words(nb.text, txt) is not False
            for nb in neighbors
        ):
            continue

        keep, score = should_rescue_hold_by_cross_attention(
            r_start, r_end, txt, speech, [nb.text for nb in neighbors], corpus_model=corpus_model
        )
        if not keep:
            continue

        # 1. Check if `rescued` is an in-place additive build upgrade of its enclosing slide (zero splitting!)
        upgraded_in_place = False
        for sp_enc in enclosing:
            if (
                sp_enc.kind in ("slide", "slide_with_motion")
                and sp_enc.thumb_bgr is not None
                and r_start >= sp_enc.start_s - 0.2
                and r_end <= sp_enc.end_s + 0.2
                and not numbers_conflict(sp_enc.text, txt)
            ):
                ok_inc, cont_inc = monotonic_edge_inclusion(sp_enc.thumb_bgr, thumb_h)
                we_s = set(words_of(sp_enc.text))
                wl_s = set(words_of(txt))
                if ok_inc and cont_inc >= 0.90 and len(wl_s) > len(we_s) and len(we_s - wl_s) <= 1:
                    upg = make_candidate(stash, sp_enc.kind, sp_enc.start_s, sp_enc.end_s, cbox, clean, txt, static_mask)
                    sp_enc.frame_path = upg.frame_path
                    sp_enc.thumb_bgr = upg.thumb_bgr
                    sp_enc.phash = upg.phash
                    sp_enc.sharpness = upg.sharpness
                    sp_enc.text = upg.text
                    upgraded_in_place = True
                    log(
                        "attention",
                        f"{span(r_start, r_end)} upgraded enclosing slide via cross-attention ({score:.2f})",
                        {"start_s": float(r_start), "end_s": float(r_end), "score": round(score, 3)},
                    )
                    break
        if upgraded_in_place:
            continue

        # 2. Anti-sandwich `A -> B -> A` guard: never carve an interior hole inside a settled slide that returns to `A`
        blocks_interior_sandwich = False
        n_tf = len(tt.frames)
        for sp_enc in enclosing:
            if (r_start - sp_enc.start_s) > 1.35 and (sp_enc.end_s - r_end) > 1.35:
                fi_b = max(0, min(n_tf - 1, int(round(max(sp_enc.start_s, r_start - 1.0) * tt.fps))))
                fi_a = max(0, min(n_tf - 1, int(round(min(sp_enc.end_s - 0.1, r_end + 1.0) * tt.fps))))
                ov_ba = (
                    tt.overlay_mask[min(len(tt.overlay_mask) - 1, fi_b)]
                    | tt.overlay_mask[min(len(tt.overlay_mask) - 1, fi_a)]
                    | tt.caption_band_mask
                )
                if not cells_differ(tt.frames[fi_b], tt.frames[fi_a], ov_ba, tt.thresh, tt.px_delta):
                    blocks_interior_sandwich = True
                    break
        if blocks_interior_sandwich:
            continue

        rescued_cand = make_candidate(stash, "slide", r_start, r_end, cbox, clean, txt, static_mask)
        _insert_rescued_span_non_overlapping(
            collected, rescued_cand, session=session, stash=stash, ocr=ocr, min_frag_s=max(2.2, min_stretch_s - 0.5)
        )
        log(
            "attention",
            f"{span(r_start, r_end)} kept by speech-to-screen cross-attention ({score:.2f})",
            {"start_s": float(r_start), "end_s": float(r_end), "score": round(score, 3)},
        )


def _insert_rescued_span_non_overlapping(
    collected: list[SpanCandidate],
    rescued: SpanCandidate,
    *,
    session: VideoSession,
    stash: FrameStash,
    ocr: OcrEngine,
    min_frag_s: float = 2.5,
) -> None:
    """Insert `rescued` chronologically, absorbing micro-slivers and re-sampling split interior halves."""
    r0, r1 = rescued.start_s, rescued.end_s
    updated: list[SpanCandidate] = []
    inserted = False
    for sp in collected:
        if sp.end_s <= r0 + 0.02:
            updated.append(sp)
            continue
        if sp.start_s >= r1 - 0.02:
            if not inserted:
                updated.append(rescued)
                inserted = True
            updated.append(sp)
            continue
        left_dur = r0 - sp.start_s
        right_dur = sp.end_s - r1
        both_kept = left_dur >= min_frag_s and right_dur >= min_frag_s
        orig_mid = 0.5 * (sp.start_s + sp.end_s)
        if left_dur >= min_frag_s:
            if (sp.kind == "motion_demo" or both_kept) and orig_mid > r0:
                updated.append(emit_demo_or_speaker(session, stash, sp.start_s, r0, sp.crop_box, ocr))
            else:
                updated.append(replace(sp, end_s=r0))
        elif left_dur > 0.0:
            rescued.start_s = min(rescued.start_s, sp.start_s)

        if not inserted:
            updated.append(rescued)
            inserted = True

        if right_dur >= min_frag_s:
            if (sp.kind == "motion_demo" or both_kept) and orig_mid < r1:
                updated.append(emit_demo_or_speaker(session, stash, r1, sp.end_s, sp.crop_box, ocr))
            else:
                updated.append(replace(sp, start_s=r1))
        elif right_dur > 0.0:
            rescued.end_s = max(rescued.end_s, sp.end_s)
    if not inserted:
        updated.append(rescued)
    collected[:] = updated
