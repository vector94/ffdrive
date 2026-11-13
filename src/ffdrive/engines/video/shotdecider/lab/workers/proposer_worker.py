"""Stage 3 Orchestrator:
1. Loads cached Stage 1 `AudioEvidence` & Stage 2 `ExecutionPlan` in <10ms;
2. Scans sanitized canvas at 2.0fps to extract visual plateaus & coherent panning strides;
3. Merges delayed spoken cues & `VISUAL_DEMO` windows via OR-gate;
4. Batch-extracts intra-window HD frames in a single sequential pass, scores sharpness + MediaPipe occlusion,
   and persists `03_candidates.json`.
"""

from __future__ import annotations

from pathlib import Path

from ffdrive.engines.video.shotdecider.lab.contracts.config import AIRuntimeConfig, AssetPaths
from ffdrive.engines.video.shotdecider.lab.contracts.schemas import (
    AudioEvidence,
    CandidateMoment,
    CandidateSet,
    ExecutionPlan,
    MediaMetadata,
)
from ffdrive.engines.video.shotdecider.lab.core.proposer_algos import (
    FrameQualityProbe,
    SanitizedKinematicScanner,
    compute_sanitized_sharpness,
    get_effective_crop_norm,
    merge_visual_and_semantic_proposals,
    plan_intra_window_sample_times,
    select_best_frame_in_window,
)
from ffdrive.engines.video.shotdecider.lab.utils.ai.mediapipe_op import SilhouetteOperator
from ffdrive.engines.video.shotdecider.lab.utils.io.video_io import extract_cropped_frames_batch, iter_downscaled_video_stream
from ffdrive.engines.video.shotdecider.lab.workers.cache_manager import CacheManager
from ffdrive.engines.video.shotdecider.lab.workers.profile_worker import build_execution_plan

CANDIDATES_CACHE_FILE = "03_candidates.json"


def propose_candidates(
    video_path: Path,
    *,
    paths: AssetPaths | None = None,
    runtime: AIRuntimeConfig | None = None,
    enable_llm: bool = True,
    force_recompute: bool = False,
    force_plan: bool = False,
) -> tuple[MediaMetadata, AudioEvidence, ExecutionPlan, CandidateSet]:
    """Run (or load cached) Stage 1 + Stage 2 + Stage 3 `CandidateSet`."""
    cfg_paths = paths or AssetPaths()
    cfg_runtime = runtime or AIRuntimeConfig()
    cache = CacheManager(cfg_paths.cache_dir)

    meta, aud, plan = build_execution_plan(
        video_path,
        paths=cfg_paths,
        runtime=cfg_runtime,
        enable_llm=enable_llm,
        force_recompute=force_plan,
    )

    if not force_recompute and not force_plan:
        cached_cands = cache.load(meta.workspace_key, CANDIDATES_CACHE_FILE, CandidateSet)
        if cached_cands is not None and cached_cands.video_hash == meta.fast_hash:
            return meta, aud, plan, cached_cands

    real_video_path = Path(meta.file_path)
    scanner = SanitizedKinematicScanner(plan)
    for ts, small_bgr in iter_downscaled_video_stream(real_video_path, sample_fps=2.0, short_side_px=288):
        scanner.update(ts, small_bgr)

    visual_windows = scanner.extract_visual_windows()
    merged_windows = merge_visual_and_semantic_proposals(visual_windows, plan, aud, scanner)

    if not merged_windows:
        empty_set = CandidateSet(
            video_hash=meta.fast_hash,
            workspace_key=meta.workspace_key,
            candidates=(),
        )
        cache.save(meta.workspace_key, CANDIDATES_CACHE_FILE, empty_set, CandidateSet)
        return meta, aud, plan, empty_set

    # Collect all intra-window sample timestamps and decode HD cropped frames in ONE sequential pass!
    window_sample_map: list[list[float]] = []
    all_target_ts: set[float] = set()
    for win in merged_windows:
        ts_list = plan_intra_window_sample_times(win, aud.prosodic_pauses_s, max_probes_per_window=3)
        window_sample_map.append(ts_list)
        all_target_ts.update(ts_list)

    crop_norm = get_effective_crop_norm(plan.visual.hygiene)
    decoded_frames = extract_cropped_frames_batch(
        real_video_path,
        sorted(all_target_ts),
        crop_norm=crop_norm,
        max_long_side_px=960,
    )

    # Skip MediaPipe segmentation if Stage 2 proved zero on-camera human presence (<0.5% max)
    check_human_occlusion = (plan.visual.human_area_mean + plan.visual.human_area_std) >= 0.005

    probe_eval_cache: dict[float, tuple[float, float]] = {}  # ts -> (sharpness_raw, human_ratio)
    if check_human_occlusion and cfg_paths.mediapipe_tflite_path.exists():
        with SilhouetteOperator(cfg_paths.mediapipe_tflite_path) as seg:
            for ts, frame_bgr in decoded_frames.items():
                sharp = compute_sanitized_sharpness(
                    frame_bgr,
                    crop_norm=crop_norm,
                    hygiene=plan.visual.hygiene,
                )
                cat_map = seg.segment_categories(frame_bgr)
                occ = round(float((cat_map > 0).mean()), 4) if cat_map.size > 0 else 0.0
                probe_eval_cache[ts] = (sharp, occ)
    else:
        for ts, frame_bgr in decoded_frames.items():
            sharp = compute_sanitized_sharpness(
                frame_bgr,
                crop_norm=crop_norm,
                hygiene=plan.visual.hygiene,
            )
            probe_eval_cache[ts] = (sharp, 0.0)

    decoded_frames.clear()

    selected_moments: list[CandidateMoment] = []
    for idx, (win, ts_list) in enumerate(zip(merged_windows, window_sample_map), start=1):
        probes: list[FrameQualityProbe] = []
        for ts in ts_list:
            if ts not in probe_eval_cache:
                continue
            sharp_raw, occ_ratio = probe_eval_cache[ts]
            stab, _ = scanner.estimate_stability_and_graphic_at(max(win.start_s, ts - 0.3), min(win.end_s, ts + 0.3))
            probes.append(
                FrameQualityProbe(
                    time_s=ts,
                    sharpness_raw=sharp_raw,
                    human_occlusion_ratio=occ_ratio,
                    stability_score=stab,
                )
            )

        moment = select_best_frame_in_window(
            win,
            probes,
            aud.prosodic_pauses_s,
            plan.chapters,
            candidate_id=idx,
        )
        selected_moments.append(moment)

    cand_set = CandidateSet(
        video_hash=meta.fast_hash,
        workspace_key=meta.workspace_key,
        candidates=tuple(selected_moments),
    )
    cache.save(meta.workspace_key, CANDIDATES_CACHE_FILE, cand_set, CandidateSet)
    return meta, aud, plan, cand_set