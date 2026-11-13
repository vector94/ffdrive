"""Web endpoints for reading and updating video capture settings in ffdrive.toml."""

from __future__ import annotations

from pathlib import Path
import threading

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, StrictBool, StrictInt

from ffdrive.core.settings import Settings, load_settings, save_settings
from ffdrive.engines import Engines, UnknownEngine, available, load
from ffdrive.web.jobs import JobQueue

DEFAULT_SECTIONS_OPTIONS: dict[str, object] = {
    "timeline_fps": 2.0,
    "timeline_width": 640,
    "min_stretch_s": 3.0,
    "min_subhold_s": 2.0,
    "occlusion_bridge_s": 6.0,
    "merge_builds": True,
}


class VideoSettingsReply(BaseModel):
    """Current video engine and `[options.video.sections]` tuning parameters."""

    video_engine: str
    available_engines: list[str]
    timeline_fps: float
    timeline_width: int
    min_stretch_s: float
    min_subhold_s: float
    occlusion_bridge_s: float
    merge_builds: bool


class VideoSettingsBody(BaseModel):
    """Updated video engine and `[options.video.sections]` tuning parameters."""

    video_engine: str
    timeline_fps: float = 2.0
    timeline_width: StrictInt = 640
    min_stretch_s: float = 3.0
    min_subhold_s: float = 2.0
    occlusion_bridge_s: float = 6.0
    merge_builds: StrictBool = True


def _current_settings(jobs: JobQueue, settings_path: Path) -> Settings:
    if settings_path.is_file():
        return load_settings(settings_path)
    return jobs.engines.settings


def _to_reply(settings: Settings) -> VideoSettingsReply:
    raw = {**DEFAULT_SECTIONS_OPTIONS, **settings.options_for("video", "sections")}
    return VideoSettingsReply(
        video_engine=settings.engine("video"),
        available_engines=available("video"),
        timeline_fps=float(raw["timeline_fps"]),  # type: ignore[arg-type]
        timeline_width=int(raw["timeline_width"]),  # type: ignore[call-overload]
        min_stretch_s=float(raw["min_stretch_s"]),  # type: ignore[arg-type]
        min_subhold_s=float(raw["min_subhold_s"]),  # type: ignore[arg-type]
        occlusion_bridge_s=float(raw["occlusion_bridge_s"]),  # type: ignore[arg-type]
        merge_builds=bool(raw["merge_builds"]),
    )


def video_settings_router(jobs: JobQueue, settings_path: Path) -> APIRouter:
    """GET and PUT `/api/settings/video`, backed by `settings_path` and live-applied to `jobs`."""
    router = APIRouter(prefix="/api/settings")
    write_lock = threading.Lock()

    @router.get("/video", response_model=VideoSettingsReply)
    def get_video_settings() -> VideoSettingsReply:
        try:
            settings = _current_settings(jobs, settings_path)
            if "sections" in available("video"):
                load("video", settings.with_engine("video", "sections"))
            return _to_reply(settings)
        except (ValueError, TypeError) as err:
            raise HTTPException(422, str(err)) from None

    @router.put("/video", response_model=VideoSettingsReply)
    def put_video_settings(body: VideoSettingsBody) -> VideoSettingsReply:
        sections_opts = {
            "timeline_fps": float(body.timeline_fps),
            "timeline_width": int(body.timeline_width),
            "min_stretch_s": float(body.min_stretch_s),
            "min_subhold_s": float(body.min_subhold_s),
            "occlusion_bridge_s": float(body.occlusion_bridge_s),
            "merge_builds": bool(body.merge_builds),
        }
        with write_lock:
            try:
                base = _current_settings(jobs, settings_path)
                merged_sections_opts = {**base.options_for("video", "sections"), **sections_opts}
                updated = (
                    base.with_engine("video", body.video_engine.strip())
                    .with_engine_options("video", "sections", merged_sections_opts)
                )
                Engines(updated).check()
                load("video", updated)
                if "sections" in available("video") and updated.engine("video") != "sections":
                    load("video", updated.with_engine("video", "sections"))
                save_settings(updated, settings_path)
            except (UnknownEngine, ValueError, TypeError) as err:
                raise HTTPException(422, str(err)) from None
            except OSError as err:
                raise HTTPException(500, f"could not write {settings_path.name}: {err.strerror or err}") from None

            runtime = (
                jobs.engines.settings.with_engine("video", updated.engine("video"))
                .with_engine_options("video", "sections", merged_sections_opts)
            )
            jobs.set_settings(runtime, reload_families=("video",))
            return _to_reply(updated)

    return router
