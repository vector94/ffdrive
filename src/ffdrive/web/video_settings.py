"""Web endpoints for choosing the video engine and setting each engine's own options, kept in ffdrive.toml."""

from __future__ import annotations

from pathlib import Path
import threading

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, StrictBool, StrictInt

from ffdrive.core.settings import Settings, load_settings, save_settings
from ffdrive.engines import Engines, UnknownEngine, available, load
from ffdrive.web.jobs import JobQueue

# The video engines offered on the Settings page, in tier order from the lightest to the most advanced.
# Engine folders not listed here (such as `pepper`) stay available in code and ffdrive.toml, hidden from the UI.
ROLES: dict[str, str] = {
    "mint": "Super-light and fast — for clean, single-layout slide talks",
    "ginger": "Most versatile — handles Teams layouts, overlays, demos and spoken cues",
    "saffron": "Most advanced (beta) — agentic vision-language curator for complex diagrams",
}
LOCAL_OLLAMA = "http://127.0.0.1:11434"


class VideoEngineChoice(BaseModel):
    """One row of the engine picker, in tier order."""

    name: str
    role: str


class GingerOptions(BaseModel):
    """`[options.video.ginger]`."""

    timeline_fps: float = 2.0
    timeline_width: StrictInt = 640
    min_stretch_s: float = 3.0
    min_subhold_s: float = 2.0
    occlusion_bridge_s: float = 6.0
    merge_builds: StrictBool = True
    use_attention: StrictBool = True  # match what was said to the screen; off: stillness alone


class SaffronOptions(BaseModel):
    """`[options.video.saffron]`; ffdrive.toml calls the address `url`."""

    use_vlm: StrictBool = True
    vlm_model: str = "gemma4:e4b-it-qat"
    ollama_url: str = LOCAL_OLLAMA
    max_vlm_calls: StrictInt = 12
    read_diagrams: StrictBool = True
    rescue_spoken_gaps: StrictBool = True
    min_stretch_s: float = 3.0


class VideoSettingsReply(BaseModel):
    """The chosen video engine, the engines shown on the page, and each configurable engine's options."""

    video_engine: str
    engines: list[VideoEngineChoice]
    ginger: GingerOptions
    saffron: SaffronOptions


class VideoSettingsBody(BaseModel):
    """The engine to use, and each configurable engine's options on the page: all of them are saved."""

    video_engine: str
    ginger: GingerOptions = GingerOptions()
    saffron: SaffronOptions = SaffronOptions()


def _engines() -> list[VideoEngineChoice]:
    there = available("video")
    return [VideoEngineChoice(name=name, role=role) for name, role in ROLES.items() if name in there]


def _current_settings(jobs: JobQueue, settings_path: Path) -> Settings:
    if settings_path.is_file():
        return load_settings(settings_path)
    return jobs.engines.settings


def _with_address(raw: dict) -> dict:
    """An engine's toml options with `url` mapped to `ollama_url`, leaving the default when `url` is absent."""
    options = {key: value for key, value in raw.items() if key != "url"}
    if "url" in raw:
        options["ollama_url"] = str(raw["url"])
    return options


def _to_reply(settings: Settings) -> VideoSettingsReply:
    chosen = settings.engine("video")
    return VideoSettingsReply(
        video_engine=chosen if chosen in ROLES else "ginger",
        engines=_engines(),
        ginger=GingerOptions(**settings.options_for("video", "ginger")),
        saffron=SaffronOptions(**_with_address(settings.options_for("video", "saffron"))),
    )


def _refuse_plain_mistakes(body: VideoSettingsBody) -> None:
    """The mistakes an admin can make on the page, refused with a plain message before any engine is built."""
    if not body.saffron.vlm_model.strip():
        raise ValueError("the vision-language model needs a name")
    if not body.saffron.ollama_url.strip().startswith(("http://", "https://")):
        raise ValueError("Ollama's address must start with http:// or https://")
    if body.saffron.max_vlm_calls < 0:
        raise ValueError("the most model calls must be 0 or more")


def _toml_tables(body: VideoSettingsBody) -> dict[str, dict]:
    ginger = {
        "timeline_fps": float(body.ginger.timeline_fps),
        "timeline_width": int(body.ginger.timeline_width),
        "min_stretch_s": float(body.ginger.min_stretch_s),
        "min_subhold_s": float(body.ginger.min_subhold_s),
        "occlusion_bridge_s": float(body.ginger.occlusion_bridge_s),
        "merge_builds": bool(body.ginger.merge_builds),
        "use_attention": bool(body.ginger.use_attention),
    }
    saffron = {
        "use_vlm": bool(body.saffron.use_vlm),
        "vlm_model": body.saffron.vlm_model.strip(),
        "url": body.saffron.ollama_url.strip().rstrip("/"),
        "max_vlm_calls": int(body.saffron.max_vlm_calls),
        "read_diagrams": bool(body.saffron.read_diagrams),
        "rescue_spoken_gaps": bool(body.saffron.rescue_spoken_gaps),
        "min_stretch_s": float(body.saffron.min_stretch_s),
    }
    return {"ginger": ginger, "saffron": saffron}


def _with_page_options(settings: Settings, tables: dict[str, dict]) -> Settings:
    """These settings with each engine's options from the page. An option the page does not show, written in
    ffdrive.toml by hand, is kept: saving the page never quietly resets it."""
    for name, table in tables.items():
        settings = settings.with_engine_options("video", name, {**settings.options_for("video", name), **table})
    return settings


def _check_all_video_engines(settings: Settings) -> None:
    load("video", settings)
    for name in ROLES:
        if name in available("video"):
            load("video", settings.with_engine("video", name))


def video_settings_router(jobs: JobQueue, settings_path: Path) -> APIRouter:
    """GET and PUT `/api/settings/video`, backed by `settings_path` and live-applied to `jobs`."""
    router = APIRouter(prefix="/api/settings")
    write_lock = threading.Lock()

    @router.get("/video", response_model=VideoSettingsReply)
    def get_video_settings() -> VideoSettingsReply:
        try:
            settings = _current_settings(jobs, settings_path)
            _check_all_video_engines(settings)
            return _to_reply(settings)
        except (UnknownEngine, ValueError, TypeError) as err:
            raise HTTPException(422, str(err)) from None

    @router.put("/video", response_model=VideoSettingsReply)
    def put_video_settings(body: VideoSettingsBody) -> VideoSettingsReply:
        with write_lock:
            try:
                _refuse_plain_mistakes(body)
                tables = _toml_tables(body)
                base = _current_settings(jobs, settings_path)
                updated = _with_page_options(base.with_engine("video", body.video_engine.strip()), tables)
                Engines(updated).check()
                if updated.engine("video") not in ROLES:
                    raise ValueError(f"{updated.engine('video')} is not offered on the Settings page")
                _check_all_video_engines(updated)
                save_settings(updated, settings_path)
            except (UnknownEngine, ValueError, TypeError) as err:
                raise HTTPException(422, str(err)) from None
            except OSError as err:
                raise HTTPException(500, f"could not write {settings_path.name}: {err.strerror or err}") from None

            runtime = _with_page_options(jobs.engines.settings.with_engine("video", updated.engine("video")), tables)
            jobs.set_settings(runtime, reload_families=("video",))
            return _to_reply(updated)

    return router
