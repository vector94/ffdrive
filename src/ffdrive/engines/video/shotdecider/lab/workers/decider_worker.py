"""Stage 4 Orchestrator (`decider_worker.py`):
Supports schema v2 (`ocr_full_text` + `subsumed_candidate_ids`) and ultra-fast JPEG re-export
into new timestamped batch folders when Stage 4 decisions are already cached.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np

from ffdrive.engines.video.shotdecider.lab.contracts.config import AIRuntimeConfig, AssetPaths
from ffdrive.engines.video.shotdecider.lab.contracts.schemas import (
    AudioEvidence,
    CandidateSet,
    DecisionManifest,
    EvaluatedCandidate,
    ExecutionPlan,
    MediaMetadata,
    OcrTextBox,
    ScreenshotVerdict,
    SemanticIntent,
)
from ffdrive.engines.video.shotdecider.lab.core.dedup_algos import finalize_subsumption_and_dedup
from ffdrive.engines.video.shotdecider.lab.core.judge_algos import (
    CandidateVisualEvidence,
    judge_single_candidate,
    prepare_ocr_masked_image,
)
from ffdrive.engines.video.shotdecider.lab.core.proposer_algos import get_effective_crop_norm
from ffdrive.engines.video.shotdecider.lab.utils.ai.ocr_op import OcrOperator
from ffdrive.engines.video.shotdecider.lab.utils.io.video_io import extract_cropped_frames_batch
from ffdrive.engines.video.shotdecider.lab.workers.cache_manager import CacheManager
from ffdrive.engines.video.shotdecider.lab.workers.proposer_worker import propose_candidates

DECISION_CACHE_FILE = "04_decision_manifest.json"
CURRENT_DECISION_SCHEMA_VERSION = 2


def _save_jpeg_unicode_safe(path: Path, bgr: np.ndarray, *, quality: int = 95) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError(f"OpenCV failed to JPEG-encode screenshot for {path}")
    path.write_bytes(buf.tobytes())


def _format_shot_filename(shot_idx: int, time_s: float, cand_id: int) -> str:
    m, s = divmod(max(0.0, time_s), 60.0)
    return f"shot_{shot_idx:03d}_{int(m):02d}m{s:04.1f}s_cand{cand_id:03d}.jpg"


def _clean_shot_dir(shot_dir: Path) -> None:
    shot_dir.mkdir(parents=True, exist_ok=True)
    for old_jpg in shot_dir.glob("shot_*.jpg"):
        old_jpg.unlink(missing_ok=True)


def decide_screenshots(
    video_path: Path,
    *,
    output_dir: Path | None = None,
    paths: AssetPaths | None = None,
    runtime: AIRuntimeConfig | None = None,
    enable_llm: bool = True,
    force_recompute: bool = False,
    force_propose: bool = False,
    force_plan: bool = False,
) -> tuple[MediaMetadata, AudioEvidence, ExecutionPlan, CandidateSet, DecisionManifest]:
    """Execute end-to-end 4-stage screenshot decision pipeline and export HD screenshots."""
    cfg_paths = paths or AssetPaths()
    cfg_runtime = runtime or AIRuntimeConfig()
    cache = CacheManager(cfg_paths.cache_dir)

    meta, aud, plan, cset = propose_candidates(
        video_path,
        paths=cfg_paths,
        runtime=cfg_runtime,
        enable_llm=enable_llm,
        force_recompute=force_propose,
        force_plan=force_plan,
    )

    real_video_path = Path(meta.file_path)
    shot_dir = (
        output_dir
        if output_dir is not None
        else (cfg_paths.cache_dir.parent / "outputs" / meta.workspace_key / "screenshots")
    )
    crop_norm = get_effective_crop_norm(plan.visual.hygiene)

    # Fast Cache Hit Path (schema v2): if Stage 4 decisions are already cached,
    # ensure accepted JPEGs exist in `shot_dir` without re-running RapidOCR over rejected candidates!
    if not force_recompute and not force_propose and not force_plan:
        cached_man = cache.load(meta.workspace_key, DECISION_CACHE_FILE, DecisionManifest)
        if (
            cached_man is not None
            and cached_man.video_hash == meta.fast_hash
            and cached_man.schema_version == CURRENT_DECISION_SCHEMA_VERSION
        ):
            _clean_shot_dir(shot_dir)
            if cached_man.accepted_count == 0:
                return meta, aud, plan, cset, cached_man

            acc_times = [
                ev.time_s
                for ev in cached_man.evaluated_candidates
                if ev.verdict is ScreenshotVerdict.ACCEPTED
            ]
            hd_acc_frames = extract_cropped_frames_batch(
                real_video_path,
                acc_times,
                crop_norm=crop_norm,
                max_long_side_px=1920,
            )
            updated_evals: list[EvaluatedCandidate] = []
            shot_idx = 0
            for ev in cached_man.evaluated_candidates:
                if ev.verdict is ScreenshotVerdict.ACCEPTED:
                    frame_bgr = hd_acc_frames.get(ev.time_s)
                    if frame_bgr is not None:
                        shot_idx += 1
                        out_file = shot_dir / _format_shot_filename(shot_idx, ev.time_s, ev.candidate_id)
                        _save_jpeg_unicode_safe(out_file, frame_bgr, quality=95)
                        ev = replace(ev, saved_image_path=str(out_file.resolve()))
                updated_evals.append(ev)
            hd_acc_frames.clear()

            rebound_man = replace(
                cached_man,
                accepted_count=shot_idx,
                evaluated_candidates=tuple(updated_evals),
            )
            cache.save(meta.workspace_key, DECISION_CACHE_FILE, rebound_man, DecisionManifest)
            return meta, aud, plan, cset, rebound_man

    _clean_shot_dir(shot_dir)

    if not cset.candidates:
        empty_man = DecisionManifest(
            video_hash=meta.fast_hash,
            workspace_key=meta.workspace_key,
            accepted_count=0,
            evaluated_candidates=(),
            schema_version=CURRENT_DECISION_SCHEMA_VERSION,
        )
        cache.save(meta.workspace_key, DECISION_CACHE_FILE, empty_man, DecisionManifest)
        return meta, aud, plan, cset, empty_man

    target_times = [c.best_frame_s for c in cset.candidates]
    hd_frames = extract_cropped_frames_batch(
        real_video_path,
        target_times,
        crop_norm=crop_norm,
        max_long_side_px=1920,
    )

    native_short = min(meta.width, meta.height)
    evidences: list[CandidateVisualEvidence] = []

    with OcrOperator() as ocr:
        for cand in cset.candidates:
            frame_bgr = hd_frames.get(cand.best_frame_s)
            if frame_bgr is None:
                frame_bgr = np.zeros((144, 256, 3), dtype=np.uint8)

            skip_ocr = (
                cand.sharpness_score < 0.08
                or cand.chapter_intent is SemanticIntent.SETUP_FILLER
                or cand.human_occlusion_ratio >= 0.30
            )
            if skip_ocr:
                boxes: tuple[OcrTextBox, ...] = ()
            else:
                ocr_input = prepare_ocr_masked_image(
                    frame_bgr,
                    crop_norm=crop_norm,
                    hygiene=plan.visual.hygiene,
                    max_long_side=960,
                )
                boxes = ocr.detect_and_read(ocr_input)

            ev = judge_single_candidate(
                cand,
                frame_bgr,
                boxes,
                crop_norm=crop_norm,
                plan=plan,
                aud=aud,
                native_short_side=native_short,
            )
            evidences.append(ev)

    evaluated = finalize_subsumption_and_dedup(evidences, plan)

    final_records: list[EvaluatedCandidate] = []
    shot_idx = 0
    for rec in evaluated:
        if rec.verdict is ScreenshotVerdict.ACCEPTED:
            frame_bgr = hd_frames.get(rec.time_s)
            if frame_bgr is not None:
                shot_idx += 1
                out_file = shot_dir / _format_shot_filename(shot_idx, rec.time_s, rec.candidate_id)
                _save_jpeg_unicode_safe(out_file, frame_bgr, quality=95)
                rec = replace(rec, saved_image_path=str(out_file.resolve()))
        final_records.append(rec)

    hd_frames.clear()

    manifest = DecisionManifest(
        video_hash=meta.fast_hash,
        workspace_key=meta.workspace_key,
        accepted_count=shot_idx,
        evaluated_candidates=tuple(final_records),
        schema_version=CURRENT_DECISION_SCHEMA_VERSION,
    )
    cache.save(meta.workspace_key, DECISION_CACHE_FILE, manifest, DecisionManifest)
    return meta, aud, plan, cset, manifest