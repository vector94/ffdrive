"""Stage 2 Orchestrator:
1. Reuses cached Stage 1 `01_audio_evidence.json` in <5ms;
2. Runs 2.0fps stream scan + `10 uniform + 10 peak` stratified AI probes;
3. Automatically short-circuits `Llama-3.1-8B` when `speech_coverage < 5%` (`ABSTAIN`);
4. Persists orthogonal `02_execution_plan.json`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ffdrive.engines.video.shotdecider.lab.contracts.config import AIRuntimeConfig, AssetPaths
from ffdrive.engines.video.shotdecider.lab.contracts.schemas import (
    AudioEvidence,
    ExecutionPlan,
    MediaMetadata,
    SemanticSourceKind,
    StratifiedProbeObservation,
    VisualPreviewSummary,
)
from ffdrive.engines.video.shotdecider.lab.core.preview_algos import VisualStreamAccumulator
from ffdrive.engines.video.shotdecider.lab.core.profiler_algos import (
    assemble_execution_plan,
    build_llama_execution_prompts,
    build_timeline_buckets,
    should_invoke_semantic_llm,
)
from ffdrive.engines.video.shotdecider.lab.utils.ai.llama_op import LlamaOperator, LlmUnavailable, llm_ready
from ffdrive.engines.video.shotdecider.lab.utils.ai.mediapipe_op import SilhouetteOperator
from ffdrive.engines.video.shotdecider.lab.utils.ai.ocr_op import OcrOperator
from ffdrive.engines.video.shotdecider.lab.utils.io.video_io import extract_frames_at_timestamps, iter_downscaled_video_stream
from ffdrive.engines.video.shotdecider.lab.workers.audio_worker import extract_audio_evidence
from ffdrive.engines.video.shotdecider.lab.workers.cache_manager import CacheManager
from ffdrive.engines.video.shotdecider.lab.workers.sandbox import run_in_sandbox

PLAN_CACHE_FILE = "02_execution_plan.json"


def _isolated_llama_plan_task(
    gguf_path: Path,
    runtime: AIRuntimeConfig,
    system_prompt: str,
    user_prompt: str,
) -> dict[str, Any]:
    """Run Llama-3.1-8B inside an isolated child process so GGUF VRAM/RAM is 100% reclaimed on exit."""
    with LlamaOperator(gguf_path, runtime) as llm:
        return llm.generate_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=1600,
            temperature=0.1,
        )


def _run_stratified_visual_preview(
    video_path: Path,
    meta: MediaMetadata,
    tflite_path: Path,
    *,
    stream_fps: float = 2.0,
    n_uniform_probes: int = 10,
    n_peak_probes: int = 10,
) -> VisualPreviewSummary:
    acc = VisualStreamAccumulator(
        native_width=meta.width,
        native_height=meta.height,
        duration_s=meta.duration_s,
        window_s=15.0,
    )
    for ts, small_bgr in iter_downscaled_video_stream(video_path, sample_fps=stream_fps, short_side_px=288):
        acc.update(ts, small_bgr)

    probe_plan = acc.select_stratified_probe_timestamps(n_uniform=n_uniform_probes, n_peaks=n_peak_probes)
    is_uni_map = dict(probe_plan)
    probe_frames = extract_frames_at_timestamps(
        video_path,
        [ts for ts, _ in probe_plan],
        max_long_side_px=960,
    )

    observations: list[StratifiedProbeObservation] = []
    with OcrOperator() as ocr, SilhouetteOperator(tflite_path) as seg:
        for ts, frame_bgr in probe_frames:
            boxes = ocr.detect_and_read(frame_bgr)
            cat_map = seg.segment_categories(frame_bgr)
            human_ratio = round(float((cat_map > 0).mean()), 4) if cat_map.size > 0 else 0.0
            observations.append(
                StratifiedProbeObservation(
                    time_s=ts,
                    is_uniform=is_uni_map.get(ts, True),
                    ocr_boxes=boxes,
                    human_area_ratio=human_ratio,
                )
            )

    return acc.finalize(observations)


def build_execution_plan(
    video_path: Path,
    *,
    paths: AssetPaths | None = None,
    runtime: AIRuntimeConfig | None = None,
    enable_llm: bool = True,
    force_recompute: bool = False,
) -> tuple[MediaMetadata, AudioEvidence, ExecutionPlan]:
    """Run (or load cached) Stage 1 + orthogonal Stage 2 `ExecutionPlan`."""
    cfg_paths = paths or AssetPaths()
    cfg_runtime = runtime or AIRuntimeConfig()
    cache = CacheManager(cfg_paths.cache_dir)

    meta, aud = extract_audio_evidence(
        video_path,
        paths=cfg_paths,
        runtime=cfg_runtime,
        force_recompute=False,
    )

    if not force_recompute:
        cached_plan = cache.load(meta.workspace_key, PLAN_CACHE_FILE, ExecutionPlan)
        if cached_plan is not None and cached_plan.video_hash == meta.fast_hash:
            return meta, aud, cached_plan

    vis = _run_stratified_visual_preview(
        Path(meta.file_path),
        meta,
        cfg_paths.mediapipe_tflite_path,
        stream_fps=2.0,
        n_uniform_probes=10,
        n_peak_probes=10,
    )

    buckets = build_timeline_buckets(vis, aud)
    llm_json: dict[str, Any] | None = None
    sem_source: SemanticSourceKind

    if not should_invoke_semantic_llm(aud):
        sem_source = "abstain_non_speech"
    elif not enable_llm or not llm_ready(cfg_runtime.ollama_url, cfg_runtime.llm_model):
        sem_source = "disabled_no_llm"
    else:
        sys_p, usr_p = build_llama_execution_prompts(vis, aud, buckets)
        try:
            llm_json = run_in_sandbox(
                _isolated_llama_plan_task,
                cfg_paths.llama_gguf_path,
                cfg_runtime,
                sys_p,
                usr_p,
            )
            sem_source = "llm_grounded"
        except (LlmUnavailable, ValueError):  # Ollama stopped answering, or its answer was not JSON
            llm_json, sem_source = None, "disabled_no_llm"

    plan = assemble_execution_plan(
        video_hash=meta.fast_hash,
        workspace_key=meta.workspace_key,
        vis=vis,
        aud=aud,
        buckets=buckets,
        llm_json=llm_json,
        semantic_source=sem_source,
    )

    cache.save(meta.workspace_key, PLAN_CACHE_FILE, plan, ExecutionPlan)
    return meta, aud, plan


# Backward-compatible alias
build_video_profile = build_execution_plan