"""The shotdecider engine: the teammate's screenshot decider (in lab/), run on this laptop's libraries and on ffdrive's
transcript. It listens to and looks at the recording, plans the talk (asking Ollama's language model when it can),
proposes the moments worth a screenshot, judges each one, and hands back each kept screenshot as a slide for the time
it covers. The four stages run in order; each later stage takes the ones before it from the cache in `work`."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path

import cv2
import numpy as np

from ffdrive.core.models import Sentence
from ffdrive.core.readable import clock
from ffdrive.engines.ocr.interface import OcrEngine
from ffdrive.engines.video.interface import Log, Progress, Shown, VideoCapture
from ffdrive.engines.video.shotdecider.lab.contracts.config import AIRuntimeConfig, AssetPaths
from ffdrive.engines.video.shotdecider.lab.contracts.schemas import (
    ExecutionPlan,
    RawSubtitleCue,
    ScreenshotVerdict,
    SlideDescription,
    TemporalMotionMode,
)
from ffdrive.engines.video.shotdecider.lab.core.alignment_algos import build_video_slide_manifest_and_params
from ffdrive.engines.video.shotdecider.lab.utils.ai.llama_op import llm_ready
from ffdrive.engines.video.shotdecider.lab.workers.audio_worker import extract_audio_evidence
from ffdrive.engines.video.shotdecider.lab.workers.decider_worker import decide_screenshots
from ffdrive.engines.video.shotdecider.lab.workers.profile_worker import build_execution_plan
from ffdrive.engines.video.shotdecider.lab.workers.proposer_worker import propose_candidates

MOVING = (TemporalMotionMode.COHERENT_PANNING, TemporalMotionMode.CONTINUOUS_ACTION)


class ShotDeciderEngine:
    def __init__(self, runtime: AIRuntimeConfig, *, use_llm: bool = True):
        self.runtime = runtime  # which Ollama model plans the talk, and where Ollama is
        self.use_llm = use_llm

    def capture(self, video: Path, *, duration_s: float, work: Path, ocr: OcrEngine, progress: Progress,
                log: Log, speech: Sequence[Sentence] = ()) -> VideoCapture:
        """Progress: listening is the first 10%, planning the talk up to 40%, proposing moments up to 70%, judging
        them the rest. The words of each slide are shotdecider's own reading (Tesseract, with any subtitle band left
        out), so `ocr` is not needed."""
        paths, runtime = AssetPaths(root=work / "shotdecider"), self.runtime
        said = [RawSubtitleCue(s.start_s, s.end_s, s.text) for s in speech if s.text.strip() and s.end_s > s.start_s]
        progress(0.0, "listening")
        _, heard = extract_audio_evidence(video, paths=paths, runtime=runtime, transcript=said, force_recompute=True)
        log("speech", f"{len(said)} sentences of what was said", {"sentences": len(said), "source": heard.source_kind})

        llm = self.use_llm and llm_ready(runtime.ollama_url, runtime.llm_model)
        if self.use_llm and not llm:
            log("planner", f"{runtime.llm_model} is not in Ollama at {runtime.ollama_url}: planning without the "
                "language model", {"model": runtime.llm_model, "url": runtime.ollama_url})
        progress(0.1, "planning the talk")
        _, _, plan = build_execution_plan(video, paths=paths, runtime=runtime, enable_llm=llm, force_recompute=True)
        log("plan", _plan_line(plan), {"motion_mode": plan.visual.motion_mode.value,
                                       "intent": plan.dominant_intent.value, "chapters": len(plan.chapters),
                                       "semantic_source": plan.semantic_source})

        progress(0.4, "proposing moments to capture")
        _, _, _, proposed = propose_candidates(video, paths=paths, runtime=runtime, enable_llm=llm,
                                               force_recompute=True)
        log("candidates", f"{len(proposed.candidates)} moments proposed", {"candidates": len(proposed.candidates)})

        progress(0.7, "judging each moment")
        meta, heard, plan, proposed, decided = decide_screenshots(
            video, output_dir=paths.root / "screenshots", paths=paths, runtime=runtime, enable_llm=llm,
            force_recompute=True)
        for verdict in decided.evaluated_candidates:
            kept = verdict.verdict is ScreenshotVerdict.ACCEPTED
            log("kept" if kept else "dropped", f"{clock(verdict.time_s)} {verdict.verdict.value}: "
                f"{verdict.audit_reason}", {"time_s": round(verdict.time_s, 2), "verdict": verdict.verdict.value,
                                            "score": round(verdict.total_score, 3)})
        slides, _ = build_video_slide_manifest_and_params(video_index=1, video_folder=video.stem, description="",
                                                          meta=meta, aud=heard, plan=plan, cset=proposed,
                                                          manifest=decided, elapsed_s=0.0)
        pictures = {v.candidate_id: Path(v.saved_image_path) for v in decided.evaluated_candidates
                    if v.verdict is ScreenshotVerdict.ACCEPTED and v.saved_image_path}
        progress(1.0, f"{len(pictures)} screenshots kept")
        return VideoCapture(_motion_share(plan), _shown(slides.slides, pictures, duration_s))


def _shown(slides: Sequence[SlideDescription], pictures: dict[int, Path], duration_s: float) -> Iterator[Shown]:
    """Each kept screenshot as a slide for the time it covers: in time order, never overlapping, read one at a time."""
    kept = sorted((s for s in slides if s.candidate_id in pictures), key=lambda s: s.coverage_start_s)
    for n, slide in enumerate(kept):
        start = max(0.0, slide.coverage_start_s)
        end = min(slide.coverage_end_s, duration_s, kept[n + 1].coverage_start_s if n + 1 < len(kept) else duration_s)
        picture = cv2.imdecode(np.fromfile(pictures[slide.candidate_id], dtype=np.uint8), cv2.IMREAD_COLOR)
        if end > start and picture is not None:
            yield Shown(start, end, "slide", picture, text=slide.ocr_full_text.strip() or None)


def _motion_share(plan: ExecutionPlan) -> float:
    """The share of the recording in continuous motion: the time of its 15-second windows that pan or keep moving."""
    windows = plan.visual.windows
    total = sum(w.end_s - w.start_s for w in windows)
    moving = sum(w.end_s - w.start_s for w in windows if w.motion_mode in MOVING)
    return round(min(1.0, moving / total), 3) if total > 0 else 0.0


def _plan_line(plan: ExecutionPlan) -> str:
    how = "with the language model" if plan.semantic_source == "llm_grounded" else "from the picture and the sound"
    return (f"{plan.visual.motion_mode.value.replace('_', ' ')} video, mostly "
            f"{plan.dominant_intent.value.replace('_', ' ')}, {len(plan.chapters)} chapters, planned {how}")
