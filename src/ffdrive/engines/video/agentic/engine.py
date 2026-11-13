"""Orchestrator for `AgenticVideoEngine`: deterministic streaming scan + bounded multimodal VLM refinement."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path

from ffdrive.core.models import ScreenKind, Sentence
from ffdrive.core.readable import span
from ffdrive.engines.ocr.interface import OcrEngine
from ffdrive.engines.video.agentic import AgenticConfig
from ffdrive.engines.video.agentic.arbiter import (
    StagedItem,
    consolidate_deterministic_builds,
    load_staged_png,
    make_thumb,
    resolve_non_overlapping,
    run_agentic_refinement,
    save_staged_png,
)
from ffdrive.engines.video.agentic.scanner import (
    SAMPLE_STEP_S,
    SlideArea,
    classify_and_read,
    extract_cropped_frame,
    find_slide_area,
    scan_timeline,
)
from ffdrive.engines.video.agentic.vlm import OllamaVlmAgent, vlm_ready
from ffdrive.engines.video.interface import Log, Progress, Shown, VideoCapture


class _MonotonicProgress:
    """Guarantees `progress` fractions stay strictly inside `[0.0, 1.0]` and never move backward."""

    def __init__(self, callback: Progress) -> None:
        self._callback = callback
        self._highest = 0.0

    def report(self, fraction: float, detail: str) -> None:
        clamped = min(1.0, max(self._highest, float(fraction)))
        self._highest = clamped
        self._callback(clamped, detail)


class AgenticVideoEngine:
    """Coarse-to-fine CV + speech + bounded local VLM video capture engine."""

    def __init__(self, config: AgenticConfig | None = None) -> None:
        self.config = config or AgenticConfig()

    def capture(
        self,
        video: Path,
        *,
        duration_s: float,
        work: Path,
        ocr: OcrEngine,
        progress: Progress,
        log: Log,
        speech: Sequence[Sentence] = (),
    ) -> VideoCapture:
        prog = _MonotonicProgress(progress)
        cfg = self.config
        frames_dir = work / "agentic_frames"

        prog.report(0.0, "finding the slide area")
        area = find_slide_area(video, progress=lambda f: prog.report(0.08 * f, "finding the slide area"))
        log("area", _area_line(area), {"box": list(area.box), "how": area.how, "share": area.share})

        if speech:
            log("speech", f"{len(speech)} spoken sentences aligned with the video", {"sentences": len(speech)})

        scan = scan_timeline(
            video,
            area=area,
            duration_s=duration_s,
            min_stretch_s=cfg.min_stretch_s,
            progress=lambda f: prog.report(0.08 + 0.37 * f, "finding where the screen settles"),
        )
        log("stretches", f"{len(scan.stretches)} stretches of unchanging picture", {"stretches": len(scan.stretches)})

        items: list[StagedItem] = []
        n_stretches = max(1, len(scan.stretches))
        for idx, st in enumerate(scan.stretches, start=1):
            prog.report(0.45 + 0.25 * (idx / n_stretches), f"reading picture {idx} of {len(scan.stretches)}")
            frame = extract_cropped_frame(video, st, area)
            if frame is None:
                continue
            kind, clean, text, edges = classify_and_read(frame, ocr)
            if kind is ScreenKind.BLANK:
                log("blank", f"{span(st.start_s, st.end_s)} dropped as a blank screen", {"start_s": st.start_s, "end_s": st.end_s})
                continue
            png_path = save_staged_png(frames_dir, idx, clean)
            items.append(
                StagedItem(
                    start_s=st.start_s,
                    end_s=st.end_s,
                    kind="speaker" if kind is ScreenKind.SPEAKER_ONLY else "slide",
                    frame_path=png_path,
                    thumb_bgr=make_thumb(clean),
                    text=text,
                    edge_density=edges,
                    seen_end_s=min(st.end_s, st.picture_s + SAMPLE_STEP_S),
                )
            )

        consolidate_deterministic_builds(items, log)

        can_use_vlm = cfg.use_vlm and cfg.max_vlm_calls > 0 and vlm_ready(cfg.ollama_url, cfg.vlm_model)
        if cfg.use_vlm and cfg.max_vlm_calls > 0 and not can_use_vlm:
            log(
                "agent",
                f"{cfg.vlm_model} is not in Ollama at {cfg.ollama_url}: continuing with deterministic vision and speech rules",
                {"model": cfg.vlm_model, "url": cfg.ollama_url, "budget": 0},
            )
            final_items = resolve_non_overlapping([it for it in items if not it.dropped], duration_s)
        elif not cfg.use_vlm or cfg.max_vlm_calls == 0:
            log(
                "agent",
                "vision-language budget is off: running deterministic vision rules only",
                {"model": cfg.vlm_model, "budget": 0},
            )
            final_items = resolve_non_overlapping([it for it in items if not it.dropped], duration_s)
        else:
            vlm = OllamaVlmAgent(cfg)
            prog.report(0.72, "checking ambiguous moments with the vision model")
            final_items = run_agentic_refinement(
                video=video,
                area=area,
                brief_holds=scan.brief_holds,
                items=items,
                speech=speech,
                duration_s=duration_s,
                frames_dir=frames_dir,
                ocr=ocr,
                vlm=vlm,
                config=cfg,
                log=log,
                progress=lambda f: prog.report(0.72 + 0.23 * f, "checking ambiguous moments with the vision model"),
            )
            log(
                "agent",
                f"vision model checked {vlm.calls_used} of {cfg.max_vlm_calls} budgeted moments ({cfg.vlm_model})",
                {"model": cfg.vlm_model, "calls_used": vlm.calls_used, "max_vlm_calls": cfg.max_vlm_calls},
            )

        return VideoCapture(scan.motion_share, _yield_shown(final_items, prog))


def _yield_shown(items: list[StagedItem], prog: _MonotonicProgress) -> Iterator[Shown]:
    """Read staged full-size PNGs one at a time in strict time order so memory stays small."""
    total = max(1, len(items))
    for idx, it in enumerate(items, start=1):
        img = load_staged_png(it.frame_path)
        it.frame_path.unlink(missing_ok=True)
        prog.report(0.95 + 0.05 * (idx / total), f"emitting state {idx} of {len(items)}")
        if img is None:
            continue
        if it.kind == "speaker":
            yield Shown(it.start_s, it.end_s, "speaker", img)
        else:
            yield Shown(it.start_s, it.end_s, "slide", img, it.text or None)
    prog.report(1.0, f"{len(items)} screen states ready")


def _area_line(area: SlideArea) -> str:
    x0, y0, x1, y1 = area.box
    where = f"slide area {x0}, {y0} to {x1}, {y1}"
    if area.how == "framed":
        return f"{where}: a framed rectangle holding {(area.share or 0.0):.0%} of the changes"
    if area.how == "groups":
        return f"{where}: around the changes, grown over the slide's background"
    return f"{where}: the whole picture, as almost nothing on it changes"
