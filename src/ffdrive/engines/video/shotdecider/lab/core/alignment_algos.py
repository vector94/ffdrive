"""Multimodal Slide-to-Transcript Pairing & Parameter Row Assembly (`alignment_algos.py`).

Computes the exact timeline interval `[coverage_start_s, coverage_end_s]` each accepted slide is
responsible for by tracing back its `subsumed_candidate_ids` build chain, then pairs the exact
spoken utterances, chapter explanation, and full OCR text for `screenshot_descriptions.json`.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from ffdrive.engines.video.shotdecider.lab.contracts.schemas import (
    AudioEvidence,
    CandidateMoment,
    CandidateSet,
    DecisionManifest,
    ExecutionPlan,
    MediaMetadata,
    RejectedCandidateAudit,
    ScreenshotVerdict,
    SlideDescription,
    SlideScoreBreakdown,
    VideoParameterRow,
    VideoSlideManifest,
)
from ffdrive.engines.video.shotdecider.lab.core.proposer_algos import lookup_chapter_at


def format_clock(sec: float) -> str:
    m, s = divmod(max(0.0, sec), 60.0)
    return f"{int(m):02d}:{s:04.1f}"


def _extract_paired_transcript(
    aud: AudioEvidence,
    cov_start_s: float,
    cov_end_s: float,
) -> str:
    """Extract spoken transcript strictly belonging to `[cov_start_s, cov_end_s]`.
    Uses complete utterances when well-bounded, or slices word-level timestamps when an
    unbroken rapid-speech segment spans far beyond a brief slide/chart window.
    """
    if aud.stats.speech_coverage < 0.05 or not aud.utterances:
        return ""

    cov_dur = max(0.5, cov_end_s - cov_start_s)
    pieces: list[str] = []

    for u in aud.utterances:
        if u.end_s <= cov_start_s or u.start_s >= cov_end_s:
            continue

        u_dur = max(0.2, u.end_s - u.start_s)
        overlap = min(cov_end_s, u.end_s) - max(cov_start_s, u.start_s)
        u_mid = 0.5 * (u.start_s + u.end_s)

        # If a single unsplit utterance is much longer than the slide's coverage window and has word timestamps,
        # slice at word level so we don't attach a 30-second monologue to a 4-second chart.
        if u.words and u_dur > (cov_dur + 8.0):
            matched_words = [
                w.word
                for w in u.words
                if (cov_start_s - 0.8) <= 0.5 * (w.start_s + w.end_s) <= (cov_end_s + 0.8)
            ]
            if matched_words:
                sep = "" if aud.language.lower().startswith("zh") else " "
                sub_txt = sep.join(w.strip() for w in matched_words if w.strip()).strip()
                if sub_txt:
                    pieces.append(sub_txt)
            continue

        if (cov_start_s <= u_mid <= cov_end_s) or (overlap / u_dur >= 0.38) or (overlap >= 1.5):
            clean_u = u.text.strip()
            if clean_u:
                pieces.append(clean_u)

    joiner = " " if not aud.language.lower().startswith("zh") else "，"
    return joiner.join(pieces).strip(" ，")


def build_video_slide_manifest_and_params(
    *,
    video_index: int,
    video_folder: str,
    description: str,
    meta: MediaMetadata,
    aud: AudioEvidence,
    plan: ExecutionPlan,
    cset: CandidateSet,
    manifest: DecisionManifest,
    elapsed_s: float,
) -> tuple[VideoSlideManifest, VideoParameterRow]:
    """Build structured `VideoSlideManifest` (`screenshot_descriptions.json`) and `VideoParameterRow` (`parameters.csv`)."""
    cand_by_id: dict[int, CandidateMoment] = {c.candidate_id: c for c in cset.candidates}

    accepted_evals = [
        ev for ev in manifest.evaluated_candidates if ev.verdict is ScreenshotVerdict.ACCEPTED
    ]

    # Step 1: Compute raw `[chain_start_s, chain_end_s]` for each accepted slide by tracing subsumed build steps
    raw_spans: list[tuple[float, float]] = []
    for ev in accepted_evals:
        chain_ids = [ev.candidate_id, *ev.subsumed_candidate_ids]
        starts = [cand_by_id[cid].window_start_s for cid in chain_ids if cid in cand_by_id]
        ends = [cand_by_id[cid].window_end_s for cid in chain_ids if cid in cand_by_id]
        r_start = min(starts) if starts else max(0.0, ev.time_s - 1.5)
        r_end = max(ends) if ends else min(meta.duration_s, ev.time_s + 1.5)
        raw_spans.append((r_start, max(r_start + 0.5, r_end)))

    # Step 2: Apply non-overlapping breathing margins `[-2.0s, +1.5s]` clamped to neighbor slide boundaries
    slides: list[SlideDescription] = []
    n_acc = len(accepted_evals)

    for idx, ev in enumerate(accepted_evals):
        r_start, r_end = raw_spans[idx]
        lower_clamp = raw_spans[idx - 1][1] if idx > 0 else 0.0
        upper_clamp = raw_spans[idx + 1][0] if idx + 1 < n_acc else meta.duration_s

        cov_start = round(max(lower_clamp, max(0.0, r_start - 2.0)), 2)
        cov_end = round(min(upper_clamp, min(meta.duration_s, r_end + 1.5)), 2)
        if cov_end <= cov_start:
            cov_start, cov_end = round(r_start, 2), round(r_end, 2)

        chap = lookup_chapter_at(plan.chapters, ev.time_s)
        cand_obj = cand_by_id.get(ev.candidate_id)
        trigger_str = cand_obj.trigger.value if cand_obj is not None else "visual_plateau"

        img_name = Path(ev.saved_image_path).name if ev.saved_image_path else f"shot_{idx + 1:03d}.jpg"
        img_rel = f"screenshots/{img_name}"

        paired_speech = _extract_paired_transcript(aud, cov_start, cov_end)
        full_ocr = ev.ocr_full_text or ev.ocr_snippet

        slides.append(
            SlideDescription(
                slide_index=idx + 1,
                candidate_id=ev.candidate_id,
                image_filename=img_name,
                image_rel_path=img_rel,
                capture_time_s=round(ev.time_s, 3),
                capture_clock=format_clock(ev.time_s),
                coverage_start_s=cov_start,
                coverage_end_s=cov_end,
                coverage_clock=f"{format_clock(cov_start)} - {format_clock(cov_end)}",
                chapter_id=chap.chapter_id,
                chapter_topic=chap.topic,
                chapter_intent=chap.intent.value,
                spoken_transcript=paired_speech,
                ocr_full_text=full_ocr,
                matched_anchors=ev.matched_anchors,
                trigger_kind=trigger_str,
                gate_mode=ev.gate_mode.value,
                scores=SlideScoreBreakdown(
                    total=ev.total_score,
                    visual_carrier=ev.visual_carrier_score,
                    semantic_support=ev.semantic_support_score,
                    anchor_corroboration=ev.anchor_corroboration_score,
                    novel_token_ratio=ev.novel_token_ratio,
                    penalty=ev.penalty_score,
                ),
                subsumed_steps_count=len(ev.subsumed_candidate_ids),
                subsumed_candidate_ids=ev.subsumed_candidate_ids,
                audit_reason=ev.audit_reason,
            )
        )

    # Step 3: Collect rejected/subsumed/deduped audit entries
    rejected_audits: list[RejectedCandidateAudit] = [
        RejectedCandidateAudit(
            candidate_id=ev.candidate_id,
            time_s=round(ev.time_s, 3),
            time_clock=format_clock(ev.time_s),
            verdict=ev.verdict.value,
            total_score=ev.total_score,
            subsumed_by_id=ev.subsumed_by_id,
            ocr_snippet=ev.ocr_snippet,
            audit_reason=ev.audit_reason,
        )
        for ev in manifest.evaluated_candidates
        if ev.verdict is not ScreenshotVerdict.ACCEPTED
    ]

    video_filename = Path(meta.file_path).name
    slide_manifest = VideoSlideManifest(
        schema_version="1.0",
        video_index=video_index,
        video_filename=video_filename,
        video_folder=video_folder,
        video_description=description,
        duration_s=round(meta.duration_s, 3),
        duration_clock=format_clock(meta.duration_s),
        resolution=f"{meta.width}x{meta.height}",
        fps=round(meta.fps, 2),
        language=aud.language,
        motion_mode=plan.visual.motion_mode.value,
        semantic_source=plan.semantic_source,
        dominant_intent=plan.dominant_intent.value,
        video_summary=plan.summary,
        planning_notes=plan.planning_notes,
        candidates_count=len(cset.candidates),
        accepted_count=manifest.accepted_count,
        slides=tuple(slides),
        rejected_audit=tuple(rejected_audits),
    )

    # Step 4: Build unified tabular parameter row for `parameters.csv` & `overall_parameters.csv`
    vis = plan.visual
    hyg = vis.hygiene
    d = plan.directives
    vc = Counter(ev.verdict for ev in manifest.evaluated_candidates)
    dur_min = max(meta.duration_s / 60.0, 1e-3)

    param_row = VideoParameterRow(
        video_idx=video_index,
        filename=video_filename,
        video_folder=video_folder,
        description=description,
        duration_s=round(meta.duration_s, 3),
        dur_clock=format_clock(meta.duration_s),
        resolution=f"{meta.width}x{meta.height}",
        fps=round(meta.fps, 2),
        language=aud.language,
        speech_coverage_pct=f"{aud.stats.speech_coverage:.1%}",
        tokens_per_min=round(aud.stats.tokens_per_minute, 1),
        active_canvas=str(hyg.active_canvas_norm),
        lock_slide_box=hyg.lock_slide_box,
        locked_slide_box=str(hyg.locked_slide_box_norm) if hyg.locked_slide_box_norm else "",
        mask_subtitle_band=hyg.mask_subtitle_band,
        subtitle_band_y=str(hyg.subtitle_band_y_norm) if hyg.subtitle_band_y_norm else "",
        corner_watermarks=len(hyg.corner_watermarks_norm),
        graphic_score=vis.graphic_structure_score,
        slide_text_salience=vis.slide_text_salience,
        carrier_window_pct=f"{vis.visual_carrier_window_ratio:.1%}",
        human_area_pct=f"{vis.human_area_mean:.1%}",
        stillness_pct=f"{vis.stillness_ratio:.1%}",
        panning_pct=f"{vis.coherent_panning_ratio:.1%}",
        cuts_per_min=vis.cuts_per_minute,
        motion_mode=vis.motion_mode.value,
        min_plateau_dwell_s=d.min_plateau_dwell_s,
        panning_stride_fraction=d.panning_stride_fraction,
        semantic_source=plan.semantic_source,
        dominant_intent=plan.dominant_intent.value,
        candidates_in=len(cset.candidates),
        accepted_shots=manifest.accepted_count,
        shots_per_min=round(manifest.accepted_count / dur_min, 2),
        subsumed_count=vc.get(ScreenshotVerdict.SUBSUMED_BY_LATER, 0),
        deduped_count=vc.get(ScreenshotVerdict.DEDUP_CROSS_VIEW, 0),
        rejected_filler_count=vc.get(ScreenshotVerdict.REJECTED_FILLER, 0),
        rejected_low_count=vc.get(ScreenshotVerdict.REJECTED_LOW_EVIDENCE, 0),
        elapsed_s=round(elapsed_s, 2),
    )

    return slide_manifest, param_row