"""The app's web server: a JSON API and one page, on this laptop only."""

from __future__ import annotations

import os
import tempfile
import shutil
import time
from collections.abc import Iterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import psycopg
from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware


from ffdrive.core import db
from ffdrive.core.catalogue import Catalogue, SourceInUseError
from ffdrive.core.settings import SETTINGS_FILE, default_settings_path
from ffdrive.search.ask import Turn, answer_question, log_search, question_trace
from ffdrive.search.export import (BUNDLE_NAME, ExportFormat, build_clean_corpus, export_summary,
                                   format_clean_export, write_bundle)
from ffdrive.cleanup.propose import refresh_proposals
from ffdrive.search.vectors import meaning_status
from ffdrive.engines.answers.interface import AnswersUnavailable
from ffdrive.search.search import SearchFilters, SearchUnavailable, search_pieces, where_of
from ffdrive.search.outbox import IndexWorker
from ffdrive.kg.service import KgWorker
from ffdrive.storage.browse import BrowseRefused, browse_path, inspect_path
from ffdrive.storage.duplicates import find_duplicates
from ffdrive.storage.importance import record_file_opening, record_opening
from ffdrive.storage.near_duplicates import NearDuplicatePair, find_near_duplicates
from ffdrive.extraction.preview import NotExtractable, extracted_file, preview_of, preview_picture
from ffdrive.storage.relation_map import NotVisible, find_files as find_map_files, may_view, neighbourhood
from ffdrive.storage.relations import run_relations
from ffdrive.processing.subclips import SubclipRecord, list_subclips, refresh_subclips
from ffdrive.storage.inventory import Inventory, PlaceRefused, ScanRunningError, UnknownPlaceError
from ffdrive.core.kinds import PAGED_KINDS, content_kind, kind_of
from ffdrive.processing.library import (choose_items, deck_document, delete_results, diff_reply, item_row, list_items, slide_picture,
                             recording_document, version_info)
from ffdrive.core.models import PRESENT_STATES, DuplicateGroup, FileRow, PlaceKind, SavingsReport, ScanReport, SourceRecord
from ffdrive.processing.package import AUDIO, find_package
from ffdrive.processing.reconstruct_video import VideoReconstructError, reconstruct_recording_video
from ffdrive.storage.savings import savings_report
from ffdrive.storage.scan import scan_place, why_not_scanned
from ffdrive.storage.tree import folder_files, mark_important, place_trees
from ffdrive.processing.versions import diff_versions, related_to, version_order
from ffdrive.web.accounts import account_name, accounts_router, guard, public_page, unreadable_request
from ffdrive.web.cleanup import CleanupRunner, cleanup_router
from ffdrive.web.jobs import JobQueue, find_files
from ffdrive.web.scans import AutoScanRunner, scans_router
from ffdrive.web.settings import settings_router
from ffdrive.web.export import export_router
from ffdrive.web.video_settings import video_settings_router
from ffdrive.engines import Engines, configured
from ffdrive.web.schemas import (AddReply, AskReply, AskRequest, BrowseReply, DeleteReply, DemoPersonaReply,
                                 DemoPersonaRequest, Document, DuplicateGroupReply, ExportSummaryReply,
                                 ExtractableReply, FileHitsReply, FileLeafReply, FilePreviewReply, ForgetReply, Health,
                                 MarkImportantReply, MarkImportantRequest, JobReply, LibraryItem, LogEntry,
                                 NearDuplicateReply, PathInspectReply, PersonaOptionReply, PlaceTotals, PlaceTreeReply,
                                 QuestionTrace, RelatedReply, RelationGraphReply, RelationsRunReply, SavingsReply,
                                 ScanReply, SearchHitReply, SearchReply, SearchRequest, SubclipReply, UploadReply,
                                 VersionDiffReply)

UI_BUILD = Path(__file__).parent / "ui_build"  # the React app, built from ui/ and committed
LOCAL_NAMES = ["127.0.0.1", "localhost"]  # this laptop's own names, the only ones the app answers to


class AddRequest(BaseModel):
    path: str
    level: Literal["A", "B"] = "A"  # for recordings: B also keeps the speech as sound


class ScanRequest(BaseModel):
    path: str
    name: str
    kind: PlaceKind | None = None  # left out: a new place is a folder, a known one keeps its kind


def create_app(*, data_dir: Path, out_dir: Path, engines: Engines | None = None, database_url: str | None = None,
               principals: frozenset[str] = frozenset({"*"}), cleanup_every_s: float = 60.0,
               auto_scan_every_s: float = 60.0,
               settings_path: Path | None = None,
               demo_personas: dict[str, frozenset[str]] | None = None,
               enforce_library_access: bool = False) -> FastAPI:
    """The app, with `engines`, else those ffdrive.toml chooses. A search part given as None is off: with no search
    model (engines.embeddings), processing has no index step; with no answer models (engines.answers), a question gets
    the passages found and why there is no answer; with no search index (engines.search_index), nothing keeps it in
    step and search answers 503. Whoever uses the app searches as `principals`, set when it starts; never from a
    request unless opt-in `demo_personas` is configured at startup (where the browser can only pick among pre-named
    personas). "*" (open to everyone) is always among them. While the app runs, the clean-up marks that are due are
    carried out every `cleanup_every_s` seconds. Every route but a few needs a signed-in account, and most of them
    an admin's: the guard in web/accounts.py checks each request before its route runs."""
    principals = frozenset(principals) | {"*"}
    persona_map: dict[str, frozenset[str]] | None = (
        {name: frozenset(ps) | {"*"} for name, ps in demo_personas.items()} if demo_personas else None
    )
    if persona_map:
        first_name = next(iter(persona_map))
        active_state = {"name": first_name, "principals": persona_map[first_name]}
    else:
        non_wild = sorted(principals - {"*"})
        active_state = {"name": ", ".join(non_wild) if non_wild else "Everyone", "principals": principals}

    def active_principals() -> frozenset[str]:
        return active_state["principals"]
    data_dir, out_dir = Path(data_dir).resolve(), Path(out_dir).resolve()
    if settings_path is not None:
        resolved_settings_path = Path(settings_path).resolve()
    elif os.environ.get("FFDRIVE_SETTINGS"):
        resolved_settings_path = Path(os.environ["FFDRIVE_SETTINGS"]).resolve()
    elif engines is not None:
        resolved_settings_path = data_dir / SETTINGS_FILE
    else:
        resolved_settings_path = default_settings_path().resolve()
    engines = engines or configured()
    engines.check()  # an engine named in ffdrive.toml that has no folder stops the app at once
    embedder = engines.embeddings
    answers = engines.answers
    index = engines.search_index
    extractor = engines.extractor
    decision = answers.decision if answers is not None else _NotSetUp()  # questions still get the passages found
    writer = answers.writer if answers is not None else _NotSetUp()
    url = database_url or db.database_url()
    Catalogue.open(url).close()  # create the tables before any request reads them
    jobs = JobQueue(data_dir=data_dir, out_dir=out_dir, engines=engines, database_url=url)
    worker = IndexWorker(url, index) if index is not None else None
    kg_worker = KgWorker(url, extractor, may_run=lambda: not jobs.busy()) if extractor is not None else None
    runner = CleanupRunner(url, data_dir, cleanup_every_s, engines.shrink)  # carries out the marks that are due
    auto_scanner = AutoScanRunner(url, auto_scan_every_s, may_scan=lambda: not jobs.busy())

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if worker is not None:
            worker.start()
        if kg_worker is not None:
            kg_worker.start()
        runner.start()
        auto_scanner.start()
        try:
            yield
        finally:
            auto_scanner.stop()
            runner.stop()
            if kg_worker is not None:
                kg_worker.stop()
            if worker is not None:
                worker.stop()

    # The guard comes before everything else each route depends on, the routes of the routers included too.
    app = FastAPI(title="ffdrive", docs_url=None, redoc_url=None, lifespan=lifespan, dependencies=[Depends(guard)])
    app.state.database_url = url  # where the guard and the accounts' routes find the sessions and the accounts
    # Only this laptop's own names: a web page elsewhere could otherwise point its name at 127.0.0.1 (DNS rebinding).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_NAMES)

    @app.middleware("http")
    async def only_ffdrives_own_page(request: Request, call_next):
        """A web page anywhere, or on another port of this laptop, can make the browser send a form, or a request with
        no body, to 127.0.0.1 with the admin's cookie, without asking first: a cookie does not tell ports apart. But it
        cannot add a header of its own without ffdrive's leave, which ffdrive never gives. So anything a page sends
        (it has an Origin) other than reading must carry X-Ffdrive: 1, as ffdrive's own page does, and come from a page
        on this laptop. No Origin: not a page, such as the command line."""
        origin = request.headers.get("origin")
        if request.method not in ("GET", "HEAD") and origin is not None and (
                request.headers.get("x-ffdrive") != "1" or urlsplit(origin).hostname not in LOCAL_NAMES):
            return JSONResponse({"detail": "this request must come from ffdrive's own page"}, status_code=403)
        return await call_next(request)
    app.mount("/assets", StaticFiles(directory=UI_BUILD / "assets", check_dir=False), name="assets")

    def catalogue() -> Iterator[Catalogue]:
        cat = Catalogue.connect(url)  # one connection per request, closed when it ends; the tables exist already
        try:
            yield cat
        finally:
            cat.close()

    app.include_router(cleanup_router(catalogue, data_dir, engines.shrink))
    app.include_router(accounts_router())
    app.include_router(settings_router(catalogue))
    app.include_router(scans_router(catalogue))
    app.include_router(video_settings_router(jobs, resolved_settings_path))  # admin-only: not open to users
    app.include_router(export_router(catalogue, data_dir, jobs, active_principals))  # admin-only too
    app.add_exception_handler(RequestValidationError, unreadable_request)  # never echoes what was sent

    @app.exception_handler(db.DatabaseUnavailable)
    def database_unavailable(request: Request, error: db.DatabaseUnavailable) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=503)  # the plain message db.py builds

    @app.exception_handler(psycopg.OperationalError)
    def connection_lost(request: Request, error: psycopg.OperationalError) -> JSONResponse:
        # The same plain message; never psycopg's own words, which can hold details of the connection.
        return JSONResponse({"detail": db.unreachable_message(url)}, status_code=503)

    @app.get("/", include_in_schema=False)
    @public_page  # anyone may have the page: it shows the sign-in to anyone not signed in
    def page():
        index = UI_BUILD / "index.html"
        if not index.exists():  # a build that failed half-way leaves the folder empty
            return PlainTextResponse("The app's page is not built: run npm --prefix ui ci && npm --prefix ui run build",
                                     status_code=503)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})  # a new build shows on the next load

    @app.get("/api/health", response_model=Health)
    def health():
        """Whether the database, search and the answer models answer; 200 either way, so the page can say how to
        start what is not running."""
        search_ok, search_message = (index or Engines().search_index).status()  # whether it runs, either way
        answers_ok, answers_message = (answers or Engines().answers).status()  # whether they run, either way
        meaning_ok, meaning_message = meaning_status(embedder)
        services_part = {"search": "ok" if search_ok else "down", "search_message": search_message,
                         "answers": "ok" if answers_ok else "down", "answers_message": answers_message,
                         "meaning": "ok" if meaning_ok else "off", "meaning_message": meaning_message,
                         "viewing_as": active_state["name"],
                         "principals": sorted(active_principals()),
                         "demo_personas": (
                             [PersonaOptionReply(name=k, principals=sorted(v)) for k, v in persona_map.items()]
                             if persona_map is not None else None
                         )}
        try:
            with db.connect(url) as conn:
                waiting = conn.execute("SELECT count(*) FROM outbox WHERE processed_at IS NULL").fetchone()[0]
        except db.DatabaseUnavailable as error:
            return Health(postgres="down", message=str(error), index_waiting=0, **services_part)  # db.py's words
        except (psycopg.Error, OSError):
            return Health(postgres="down", message=db.unreachable_message(url), index_waiting=0, **services_part)
        return Health(postgres="ok", message="The database is running.", index_waiting=waiting, **services_part)

    @app.post("/api/demo-persona", response_model=DemoPersonaReply)
    def switch_demo_persona(request: DemoPersonaRequest):
        if persona_map is None:
            raise HTTPException(404, "demo persona switching is not enabled")
        chosen = persona_map.get(request.name)
        if chosen is None:
            raise HTTPException(400, f"unknown demo persona: {request.name}")
        active_state["name"] = request.name
        active_state["principals"] = chosen
        return {"viewing_as": active_state["name"], "principals": sorted(chosen)}

    @app.post("/api/add", response_model=AddReply)
    def add(request: AddRequest):
        try:
            path = Path(request.path).expanduser()
        except (RuntimeError, ValueError):  # "~name" for a user this computer does not know, or cannot look up
            raise HTTPException(400, f"no such file or folder: {request.path}") from None
        if path.is_dir():
            found, skipped = find_files(path)
        elif path.is_file():
            found, skipped = ([path], []) if kind_of(path) else ([], [path])
        else:
            raise HTTPException(400, f"no such file or folder: {request.path}")
        queued = jobs.add([p.resolve() for p in found], level=request.level)
        return {"queued": [job.name for job in queued], "skipped": [p.name for p in skipped]}

    @app.get("/api/fs/browse", response_model=BrowseReply)
    def browse(path: str = ""):
        try:
            listing = browse_path(path)
        except BrowseRefused as e:
            raise HTTPException(400, str(e)) from None
        except OSError as e:
            raise HTTPException(400, why_not_scanned(e)) from None
        return {
            "path": str(listing.path),
            "parent": str(listing.parent) if listing.parent is not None else None,
            "selected_file": str(listing.selected_file) if listing.selected_file is not None else None,
            "entries": [{"name": entry.name, "path": str(entry.path), "kind": entry.kind,
                         "size_bytes": entry.size_bytes} for entry in listing.entries],
        }

    @app.get("/api/fs/inspect", response_model=PathInspectReply)
    def inspect(path: str = ""):
        found = inspect_path(path)
        return {"exists": found.exists, "kind": found.kind,
                "resolved": str(found.resolved) if found.resolved is not None else None,
                "processable": found.processable}

    @app.post("/api/upload", response_model=UploadReply)
    def upload(files: list[UploadFile], level: Annotated[Literal["A", "B"], Form()] = "A",
               modified: Annotated[list[int] | None, Form()] = None):
        """Save the files sent and queue them. `modified` gives each file's own modified time, in milliseconds as
        browsers give it, in the same order: the saved copy keeps it, so its date is the file's, not the upload's."""
        modified = modified or []
        uploads = data_dir / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        saved = []
        for index, file in enumerate(files):
            name = Path(file.filename or "upload").name
            if not kind_of(Path(name)):
                continue
            target = uploads / name
            n = 2
            while target.exists():  # never overwrite an earlier upload
                target = uploads / f"{Path(name).stem} ({n}){Path(name).suffix}"
                n += 1
            with target.open("wb") as out:
                shutil.copyfileobj(file.file, out)
            if index < len(modified) and modified[index] > 0:
                os.utime(target, (modified[index] / 1000, modified[index] / 1000))
            saved.append(target)
        return {"queued": [job.name for job in jobs.add(saved, level=level)]}

    @app.get("/api/jobs", response_model=list[JobReply])
    def job_list():
        return jobs.snapshot()

    def _allowed_contents(cat: Catalogue) -> set[int]:
        allowed = sorted(set(active_principals()) | {"*"})
        return {
            row[0]
            for row in cat.connection.execute(
                "SELECT content_id FROM content_access WHERE allowed_principals && %s::text[]",
                (allowed,),
            )
        }

    @app.get("/api/items", response_model=list[LibraryItem])
    def library(response: Response, limit: int | None = Query(None, ge=1), offset: int = Query(0, ge=0),
                q: str = Query("", max_length=200),
                kind: Literal["recording", "pdf", "pptx", "document", "image"] | None = None,
                place: str | None = Query(None, max_length=500),
                sort: Literal["newest", "name", "kind", "length", "before", "after", "saved"] = "newest",
                order: Literal["asc", "desc"] = "asc",
                cat: Catalogue = Depends(catalogue)):
        """The library, newest first unless `sort` names a column to sort by, `order` ascending or descending,
        narrowed to the files whose name holds every word of `q`, of `kind` and in `place`; filtered and sorted
        before it is paged, so a page is of the whole list."""
        rows = list_items(cat, out_dir)
        if enforce_library_access:
            allowed_ids = _allowed_contents(cat)
            rows = [item for item in rows if item["id"] in allowed_ids]
        return _page(choose_items(rows, q=q, kind=kind, place=place, sort=sort, order=order), response, limit, offset)

    @app.get("/api/items/{item_id}", response_model=Document)
    def document(item_id: int, cat: Catalogue = Depends(catalogue)):
        if enforce_library_access and item_id not in _allowed_contents(cat):
            raise HTTPException(404, "not in the library")
        try:
            kind = cat.source(item_id).kind
        except KeyError:
            raise HTTPException(404, "not in the library") from None
        record_opening(cat, item_id, datetime.now(UTC))
        document = deck_document(cat, item_id) if kind in PAGED_KINDS else recording_document(cat, item_id)
        return document | {"item": item_row(cat, item_id, out_dir)}  # for the viewer's header

    def known_item(cat: Catalogue, item_id: int) -> SourceRecord:
        if enforce_library_access and item_id not in _allowed_contents(cat):
            raise HTTPException(404, "not in the library")
        try:
            return cat.source(item_id)
        except KeyError:
            raise HTTPException(404, "not in the library") from None

    @app.get("/api/items/{item_id}/audio")
    def audio(item_id: int, cat: Catalogue = Depends(catalogue)):
        """A recording's speech kept as sound, for Watch mode. FileResponse answers byte ranges, so it can be scrubbed."""
        src = known_item(cat, item_id)
        package = find_package(out_dir, src.path, src.sha256)
        sound = package / AUDIO if package is not None else None
        if sound is None or not sound.is_file():
            raise HTTPException(404, "this recording's smaller version keeps no sound")
        return FileResponse(sound, media_type="audio/ogg")

    @app.get("/api/items/{item_id}/reconstruct.mp4")
    def reconstruct_item_video(item_id: int, metadata_only: bool = False, cat: Catalogue = Depends(catalogue)):
        """Reconstruct a playable 1280x720 MP4 video for a recording — using kept slides/audio when available, or
        synthesizing vector slide cards, subtitles, and offline speech purely from text and timing metadata."""
        src = known_item(cat, item_id)
        if src.kind != "recording":
            raise HTTPException(400, "only recordings can be reconstructed as video")
        handle = tempfile.NamedTemporaryFile(prefix="ffdrive-reconstruct-", suffix=".mp4", delete=False)
        handle.close()
        tmp_mp4 = Path(handle.name)
        try:
            reconstruct_recording_video(
                cat,
                item_id,
                tmp_mp4,
                data_dir=data_dir,
                out_dir=out_dir,
                metadata_only=metadata_only,
            )
        except VideoReconstructError as err:
            tmp_mp4.unlink(missing_ok=True)
            raise HTTPException(422, str(err)) from None
        except BaseException:
            tmp_mp4.unlink(missing_ok=True)
            raise
        stem = src.path.stem.replace('"', "").replace("\r", "").replace("\n", "") or f"recording-{item_id}"
        suffix = "-metadata-reconstructed.mp4" if metadata_only else "-reconstructed.mp4"
        return FileResponse(
            tmp_mp4,
            media_type="video/mp4",
            filename=f"{stem}{suffix}",
            background=BackgroundTask(os.unlink, str(tmp_mp4)),
        )

    @app.get("/api/items/{item_id}/slides")
    def create_item_slides(
        item_id: int,
        format: Literal["pptx", "pdf"] = "pptx",
        metadata_only: bool = False,
        cat: Catalogue = Depends(catalogue),
    ):
        """Smart-generate an editable widescreen PowerPoint (.pptx) or .pdf slide deck from a recording — capturing
        shown slides, synthesizing structured topic slides from spoken discussion, and embedding verbatim speaker notes."""
        from ffdrive.processing.slide_creator import SlideCreationError, create_recording_slides

        src = known_item(cat, item_id)
        if src.kind != "recording":
            raise HTTPException(400, "only recordings can be turned into smart slide decks")
        ext = "pdf" if format == "pdf" else "pptx"
        handle = tempfile.NamedTemporaryFile(prefix="ffdrive-slides-", suffix=f".{ext}", delete=False)
        handle.close()
        tmp_deck = Path(handle.name)
        try:
            create_recording_slides(
                cat,
                item_id,
                tmp_deck,
                data_dir=data_dir,
                out_dir=out_dir,
                fmt=format,
                include_images=not metadata_only,
            )
        except SlideCreationError as err:
            tmp_deck.unlink(missing_ok=True)
            raise HTTPException(422, str(err)) from None
        except BaseException:
            tmp_deck.unlink(missing_ok=True)
            raise
        stem = src.path.stem.replace('"', "").replace("\r", "").replace("\n", "") or f"recording-{item_id}"
        media = (
            "application/pdf"
            if ext == "pdf"
            else "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        )
        return FileResponse(
            tmp_deck,
            media_type=media,
            filename=f"{stem}-smart-slides.{ext}",
            background=BackgroundTask(os.unlink, str(tmp_deck)),
        )

    @app.get("/api/items/{item_id}/related", response_model=RelatedReply)
    def related(item_id: int, cat: Catalogue = Depends(catalogue)):
        known_item(cat, item_id)
        summary = related_to(cat, item_id)
        versions = summary.older_versions + summary.newer_versions
        openable = cat.in_library([v.content_id for v in versions])
        return {"copies": [{"place_name": c.place_name, "place_kind": c.place_kind, "path": str(c.path)}
                           for c in summary.copies],
                "older_versions": [asdict(v) | {"in_library": v.content_id in openable} for v in summary.older_versions],
                "newer_versions": [asdict(v) | {"in_library": v.content_id in openable} for v in summary.newer_versions],
                "recordings_showing": [asdict(s) for s in summary.recordings_showing],
                "decks_shown": [asdict(s) for s in summary.decks_shown],
                "shared_slides": [asdict(s) for s in summary.shared_slides]}

    @app.get("/api/items/{item_id}/diff/{other_id}", response_model=VersionDiffReply)
    def diff(item_id: int, other_id: int, cat: Catalogue = Depends(catalogue)):
        """Two versions of a document slide by slide, the older on the left, whichever of them is open."""
        sources = [known_item(cat, item_id), known_item(cat, other_id)]
        if item_id == other_id:
            raise HTTPException(400, "choose another version to compare with")
        if any(src.kind not in ("pdf", "pptx") for src in sources):
            raise HTTPException(400, "only PDFs and PowerPoint decks can be compared")
        older, newer = version_order(cat, item_id, other_id)
        entries = diff_versions(cat, older, newer)
        return {"older": version_info(cat, older), "newer": version_info(cat, newer),
                "counts": {change: sum(entry.change == change for entry in entries)
                           for change in ("unchanged", "changed", "added", "removed")},
                "slides": [diff_reply(cat, entry) for entry in entries]}

    @app.get("/api/items/{item_id}/log", response_model=list[LogEntry])
    def processing_log(item_id: int, cat: Catalogue = Depends(catalogue)):
        """The latest processing run's entries, in order; [] for a file processed before the log existed."""
        try:
            cat.source(item_id)
        except KeyError:
            raise HTTPException(404, "not in the library") from None
        return [asdict(entry) for entry in cat.last_run_log(item_id)]

    @app.delete("/api/items/{item_id}", response_model=DeleteReply)
    def delete(item_id: int, cat: Catalogue = Depends(catalogue)):
        if jobs.busy():
            raise HTTPException(409, "wait until processing has finished")
        try:
            delete_results(cat, item_id, data_dir=data_dir, out_dir=out_dir)
        except KeyError:
            raise HTTPException(404, "not in the library") from None
        except SourceInUseError as e:
            shown = "slides" if cat.source(item_id).kind == "pptx" else "pages"
            raise HTTPException(409, f"recordings still show its {shown}: {', '.join(e.users)}; delete them first") \
                from None
        return {"deleted": item_id}

    @app.post("/api/search", response_model=SearchReply)
    def search_route(request: SearchRequest, cat: Catalogue = Depends(catalogue)):
        """Passages for anything typed, with where each one is; only from files the app's users may open."""
        if not request.query.strip():
            raise HTTPException(400, "type something to search for")
        if index is None:
            raise HTTPException(503, NO_INDEX)
        who = active_principals()
        filters = SearchFilters(places=request.places, kinds=request.kinds, after=request.after,
                                before=request.before, include_older_versions=request.include_older_versions)
        started = time.monotonic()
        try:
            result = search_pieces(cat, index, embedder, request.query, principals=who,
                                   filters=filters, limit=request.limit)
        except SearchUnavailable as e:
            raise HTTPException(503, str(e)) from None
        trace_id = log_search(cat, request.query, who, result, started)
        return SearchReply(hits=[hit_reply(hit) for hit in result.hits], steps=result.steps, trace_id=trace_id)

    @app.post("/api/ask", response_model=AskReply)
    def ask_route(request: AskRequest, cat: Catalogue = Depends(catalogue)):
        """An answer built only from passages, with its sources; or nothing found; or, without the models, the
        passages and how to start them."""
        if not request.question.strip():
            raise HTTPException(400, "type a question")
        if index is None:
            raise HTTPException(503, NO_INDEX)
        who = active_principals()
        filters = SearchFilters(places=request.places, kinds=request.kinds, after=request.after,
                                before=request.before, include_older_versions=request.include_older_versions)
        try:
            answer = answer_question(cat, index, embedder, request.question, principals=who,
                                     decision=decision, writer=writer, filters=filters,
                                     history=[Turn(turn.question, turn.answer) for turn in request.history])
        except SearchUnavailable as e:
            raise HTTPException(503, str(e)) from None
        return AskReply(status=answer.status, text=answer.text, citations=[asdict(c) for c in answer.citations],
                        hits=[hit_reply(hit) for hit in answer.hits], trace_id=answer.trace_id,
                        message=answer.message)

    @app.get("/api/questions/{trace_id}", response_model=QuestionTrace)
    def question_route(trace_id: str, cat: Catalogue = Depends(catalogue)):
        """How a search or an answer was found, step by step; never one that showed a file the caller may not
        open."""
        trace = question_trace(cat, trace_id, principals=active_principals())
        if trace is None:
            raise HTTPException(404, "no such question")
        return trace

    @app.get("/api/relations/files", response_model=FileHitsReply)
    def relation_files_route(q: str = "", limit: int = Query(50, ge=1, le=200),
                             cat: Catalogue = Depends(catalogue)):
        hits = find_map_files(cat, q, active_principals(), limit=limit)
        return {"query": q.strip(), "hits": [asdict(hit) for hit in hits]}

    @app.get("/api/relations/graph", response_model=RelationGraphReply)
    def relation_graph_route(file: int, keep: list[str] = Query([]), cat: Catalogue = Depends(catalogue)):
        kept: list[int] = []
        for raw in keep:
            if raw.strip():
                try:
                    kept.extend(int(part) for part in raw.split(","))
                except ValueError:
                    raise HTTPException(422, "keep must be comma-separated file ids") from None
        try:
            graph = neighbourhood(cat, file, active_principals(), keep=kept)
        except NotVisible:
            raise HTTPException(404, "no such file you may open") from None
        return {
            "focus": graph.focus,
            "nodes": [asdict(node) for node in graph.nodes],
            "edges": [asdict(edge) for edge in graph.edges],
        }

    def viewable(cat: Catalogue, file_id: int) -> FileRow:
        """A file of a scanned place the map's viewer may view; 404 for any other, the same either way, so nobody
        learns of a file they may not view."""
        row = Inventory(cat).file_by_id(file_id)
        if row is None or not may_view(cat, file_id, active_principals()):
            raise HTTPException(404, f"no file {file_id} you may view")
        return row

    @app.get("/api/files/{file_id}/preview", response_model=FilePreviewReply)
    def file_preview(file_id: int, cat: Catalogue = Depends(catalogue)):
        """A file's first pages and opening text, before it is downloaded."""
        row = viewable(cat, file_id)
        try:
            preview = preview_of(cat, row, data_dir)
        except NotExtractable as refused:
            raise HTTPException(409, refused.reason) from None
        root = Path(Inventory(cat).place_roots()[row.place_name])
        in_library = row.content_id is not None and bool(cat.in_library([row.content_id]))
        return {"file_id": row.id, "name": row.path.name, "place": row.place_name,
                "path": row.path.relative_to(root).as_posix(), "kind": content_kind(row.path),
                "size_bytes": row.size_bytes, "modified_at": row.modified_at} | asdict(preview) | {
                "library_link": f"#/library/{row.content_id}" if in_library else None}

    @app.get("/api/files/{file_id}/pages/{page}")
    def file_page(file_id: int, page: int, cat: Catalogue = Depends(catalogue)):
        row = viewable(cat, file_id)
        try:
            return FileResponse(preview_picture(cat, row, page, data_dir), media_type="image/png")
        except NotExtractable as refused:
            raise HTTPException(404, refused.reason) from None

    @app.get("/api/files/{file_id}/extractable", response_model=ExtractableReply)
    def file_extractable(file_id: int, cat: Catalogue = Depends(catalogue)):
        """Whether the file can be downloaded now: asked before the download, so a refusal is shown on the page and
        never saved under the file's name."""
        row = viewable(cat, file_id)
        try:
            extracted_file(cat, row, data_dir)
        except NotExtractable as refused:
            raise HTTPException(409, refused.reason) from None
        return {"extractable": True}

    @app.get("/api/files/{file_id}/download")
    def file_download(file_id: int, cat: Catalogue = Depends(catalogue)):
        """The file itself, to save, or for a compressed file a copy rebuilt and checked, under the original's name;
        counted as an opening, for its importance."""
        row = viewable(cat, file_id)
        try:
            path = extracted_file(cat, row, data_dir)
        except NotExtractable as refused:
            raise HTTPException(409, refused.reason) from None
        record_file_opening(cat, row.id, datetime.now(UTC))
        return FileResponse(path, filename=row.path.name)

    @app.post("/api/relations/run", response_model=RelationsRunReply)
    def relation_run_route(cat: Catalogue = Depends(catalogue)):
        return asdict(run_relations(cat, datetime.now(UTC)))

    @app.get("/api/export/summary", response_model=ExportSummaryReply)
    def export_summary_route(places: list[str] | None = Query(None),
                             kinds: list[Literal["recording", "pdf", "pptx", "document", "image"]] | None = Query(None),
                             include_older_versions: bool = False,
                             cat: Catalogue = Depends(catalogue)):
        filters = SearchFilters(places=places, kinds=kinds, include_older_versions=include_older_versions)
        return asdict(export_summary(cat, principals=active_principals(), filters=filters,
                                     include_older_versions=include_older_versions))

    @app.get("/api/export")
    def export_route(format: ExportFormat = "jsonl",
                     places: list[str] | None = Query(None),
                     kinds: list[Literal["recording", "pdf", "pptx", "document", "image"]] | None = Query(None),
                     include_older_versions: bool = False,
                     cat: Catalogue = Depends(catalogue)):
        filters = SearchFilters(places=places, kinds=kinds, include_older_versions=include_older_versions)
        if format == "bundle":  # a zip with the slides' pictures and the speech: built in a file, removed once sent
            handle = tempfile.NamedTemporaryFile(prefix="ffdrive-export-", suffix=".zip", delete=False)
            try:
                with handle:
                    write_bundle(cat, handle, data_dir=data_dir, principals=active_principals(), filters=filters,
                                 include_older_versions=include_older_versions)
            except BaseException:
                os.unlink(handle.name)
                raise
            return FileResponse(handle.name, media_type="application/zip", filename=BUNDLE_NAME,
                                background=BackgroundTask(os.unlink, handle.name))
        corpus = build_clean_corpus(cat, principals=active_principals(), filters=filters,
                                    include_older_versions=include_older_versions)
        body = format_clean_export(corpus, format)
        ext = {"jsonl": "jsonl", "json": "json", "markdown": "md"}[format]
        media = {
            "jsonl": "application/x-ndjson; charset=utf-8",
            "json": "application/json; charset=utf-8",
            "markdown": "text/markdown; charset=utf-8",
        }[format]
        return Response(
            content=body,
            media_type=media,
            headers={"Content-Disposition": f'attachment; filename="ffdrive-clean-data.{ext}"'},
        )

    @app.get("/api/slides/{slide_id}/image")
    def slide_image(slide_id: int, cat: Catalogue = Depends(catalogue)):
        try:
            slide = cat.get_slide(slide_id)
        except KeyError:
            raise HTTPException(404, "no such slide") from None
        picture = slide_picture(cat, slide_id, data_dir)
        if picture is None:
            if slide.page_number is None:
                raise HTTPException(404, "no picture for this slide")
            raise HTTPException(404, f"the file is gone: {cat.source(slide.origin_source_id).path}")
        return FileResponse(picture, media_type="image/png" if picture.suffix == ".png" else "image/webp")

    @app.get("/api/thumbnails/{name}")
    def thumbnail(name: str):
        path = data_dir / "thumbnails" / name
        if Path(name).name != name or name.startswith(".") or not path.is_file():
            raise HTTPException(404, "no such thumbnail")
        return FileResponse(path, media_type="image/webp")

    @app.post("/api/scan", response_model=ScanReply)
    def scan(request: ScanRequest, cat: Catalogue = Depends(catalogue)):
        if not request.path.strip():  # an empty path would scan the folder the app runs in
            raise HTTPException(400, "give the folder to scan")
        try:
            folder = Path(request.path).expanduser()
        except (RuntimeError, ValueError):  # "~name" for a user this computer does not know, or cannot look up
            raise HTTPException(400, f"no such folder: {request.path}") from None
        name = request.name.strip()
        if not name:
            raise HTTPException(400, "give the place a name")
        if jobs.busy():
            raise HTTPException(409, "wait until processing has finished")
        try:
            report = scan_place(cat, folder, name=name, kind=request.kind)
        except PlaceRefused as e:  # the name is taken or kept for the app, the folder overlaps a place, or a scan runs
            raise HTTPException(409, why_not_scanned(e)) from None
        except OSError as e:  # no such folder, or one that cannot be opened
            raise HTTPException(400, why_not_scanned(e)) from None
        refresh_subclips(cat)
        now = datetime.now(UTC)
        refresh_proposals(cat, now)
        run_relations(cat, now)
        return _scan_reply(report) | {"root": Inventory(cat).place_roots()[report.place_name]}

    @app.get("/api/places", response_model=list[PlaceTotals])
    def places(cat: Catalogue = Depends(catalogue)):
        inventory = Inventory(cat)
        files = inventory.files(PRESENT_STATES)
        roots = inventory.place_roots()
        return [place | {"root": roots.get(place["name"], "")}  # a place forgotten between the reads is left out
                for place in _place_totals(inventory.places(), files)]

    @app.get("/api/tree", response_model=list[PlaceTreeReply])
    def tree(cat: Catalogue = Depends(catalogue)):
        return [asdict(place) for place in place_trees(cat)]

    @app.get("/api/tree/files", response_model=list[FileLeafReply])
    def tree_files(response: Response, place: str, path: str = "", limit: int = Query(50, ge=1, le=500),
                   offset: int = Query(0, ge=0), cat: Catalogue = Depends(catalogue)):
        """One page of the files directly in a folder, the largest first; X-Total-Count says how many there are."""
        try:
            files, total = folder_files(cat, place, path, limit, offset)
        except UnknownPlaceError as e:
            raise HTTPException(404, str(e)) from None
        response.headers["X-Total-Count"] = str(total)
        return [asdict(file) for file in files]

    @app.delete("/api/places/{name:path}", response_model=ForgetReply)  # :path: a name may hold "/"
    def forget(name: str, cat: Catalogue = Depends(catalogue)):
        if jobs.busy():
            raise HTTPException(409, "wait until processing has finished")
        try:
            removed = Inventory(cat).forget_place(name)  # the catalogue's rows only, never a file on disk
        except UnknownPlaceError as e:
            raise HTTPException(404, str(e)) from None
        except ScanRunningError as e:
            raise HTTPException(409, str(e)) from None
        now = datetime.now(UTC)
        refresh_proposals(cat, now)
        run_relations(cat, now)
        return {"forgotten": name, "files": removed}

    @app.put("/api/important", response_model=MarkImportantReply)
    def mark_important_route(request: MarkImportantRequest, who: str = Depends(account_name),
                             cat: Catalogue = Depends(catalogue)):
        """The admin marks, or unmarks, as important a file or a whole folder on the space map; the clean-up proposals
        follow at once."""
        try:
            there, changed = mark_important(cat, request.place, request.path, request.important)
        except (UnknownPlaceError, LookupError) as missing:
            raise HTTPException(404, str(missing)) from None
        if changed:
            now = datetime.now(UTC)
            if request.important:
                from ffdrive.cleanup.marks import Marks

                marks = Marks(cat)
                open_by_file = marks.open_marks()
                with cat.transaction():
                    for row in Inventory(cat).files(PRESENT_STATES):
                        if not row.important:
                            continue
                        existing = open_by_file.get(row.id)
                        if existing is None:
                            continue
                        if existing.status == "proposed":
                            marks.set_status(existing.id, "withdrawn", who, {"reason": "marked important"})
                        elif existing.status == "approved":
                            marks.set_status(
                                existing.id,
                                "cancelled",
                                who,
                                {"reason": "marked important"},
                                finished_at=now,
                                outcome="cancelled because the file was marked important",
                            )
            refresh_proposals(cat, now)
        return {"files": there, "changed": changed}

    @app.get("/api/duplicates", response_model=list[DuplicateGroupReply])
    def duplicates(response: Response, limit: int | None = Query(None, ge=1), offset: int = Query(0, ge=0),
                   cat: Catalogue = Depends(catalogue)):
        return _page([_group_reply(group) for group in find_duplicates(cat)], response, limit, offset)

    @app.get("/api/subclips", response_model=list[SubclipReply])
    def subclips(response: Response, limit: int | None = Query(None, ge=1), offset: int = Query(0, ge=0),
                 cat: Catalogue = Depends(catalogue)):
        return _page([_subclip_reply(rec) for rec in list_subclips(cat)], response, limit, offset)

    @app.get("/api/near-duplicates", response_model=list[NearDuplicateReply])
    def near_duplicates(response: Response, limit: int | None = Query(None, ge=1), offset: int = Query(0, ge=0),
                        cat: Catalogue = Depends(catalogue)):
        return _page([_near_duplicate_reply(pair) for pair in find_near_duplicates(cat)], response, limit, offset)

    @app.get("/api/savings", response_model=SavingsReply, response_model_exclude_none=True)
    def savings(files: bool = False, cat: Catalogue = Depends(catalogue)):
        return _savings_reply(savings_report(cat, data_dir), with_files=files)

    return app


def _page(rows: list, response: Response, limit: int | None, offset: int) -> list:
    """One page of a long list, with the whole list's length in X-Total-Count. Without a limit, the rest of the list,
    so a caller that asks for no page gets the whole list as before."""
    response.headers["X-Total-Count"] = str(len(rows))
    return rows[offset:] if limit is None else rows[offset:offset + limit]


def _scan_reply(report: ScanReport) -> dict:
    """A scan report as JSON: the totals by kind as {kind: {files, bytes}}, and each folder that could not be opened."""
    return asdict(report) | {
        "by_kind": {kind: {"files": count, "bytes": size} for kind, (count, size) in report.by_kind.items()},
        "unopened_folders": [{"path": str(folder), "reason": reason} for folder, reason in report.unopened_folders]}


def _place_totals(places: list[tuple[str, PlaceKind]], files: list[FileRow]) -> list[dict]:
    """Each scanned place, by name: its files and bytes, its totals by kind, and how many files are empty or cannot be
    read; all 0 for a place with no files present. Counted the way a scan counts, so the numbers match its report.
    `flagged` lists those empty files and files that cannot be read, by path, each with its state and why (8.8).
    A file whose place is not listed, because the place was forgotten after the files were read, is left out."""
    totals = {name: {"name": name, "kind": kind, "files": 0, "bytes": 0, "by_kind": {}, "empty": 0, "unreadable": 0,
                     "flagged": []}
              for name, kind in places}
    for row in files:  # by place, then path
        place = totals.get(row.place_name)
        if place is None:
            continue
        of_kind = place["by_kind"].setdefault(content_kind(row.path), {"files": 0, "bytes": 0})
        place["files"] += 1
        place["bytes"] += row.size_bytes
        of_kind["files"] += 1
        of_kind["bytes"] += row.size_bytes
        if row.state in ("empty", "unreadable"):
            place[row.state] += 1
            place["flagged"].append({"path": str(row.path), "state": row.state, "note": row.note})
    return list(totals.values())


def _group_reply(group: DuplicateGroup) -> dict:
    """A duplicate group as JSON: its copies in keep order, so the kept one comes first and is marked."""
    return {"content_id": group.content_id, "sha256": group.sha256, "size_bytes": group.size_bytes,
            "extra_bytes": group.extra_bytes, "keep": _copy_reply(group.keep),
            "copies": [_copy_reply(row) | {"keep": row.id == group.keep.id} for row in group.copies],
            "match": group.match, "differs_in": group.differs_in}


def _copy_reply(row: FileRow) -> dict:
    """Where one copy of a file is."""
    return {"place_name": row.place_name, "place_kind": row.place_kind, "path": str(row.path)}


def _subclip_reply(rec: SubclipRecord) -> dict:
    return {
        "child_content_id": rec.child_content_id,
        "parent_content_id": rec.parent_content_id,
        "child": _copy_reply(rec.child_file),
        "parent": _copy_reply(rec.parent_file),
        "child_size_bytes": rec.child_file.size_bytes,
        "parent_size_bytes": rec.parent_file.size_bytes,
        "child_duration_s": rec.child_duration_s,
        "parent_duration_s": rec.parent_duration_s,
        "offset_s": rec.offset_s,
        "end_s": rec.end_s,
        "matched_share": rec.matched_share,
        "audio_coverage": rec.audio_coverage,
        "visual_coverage": rec.visual_coverage,
        "max_unmatched_s": rec.max_unmatched_s,
        "quality_ok": rec.quality_ok,
        "extraction_verified": rec.extraction_verified,
        "ready_to_clean": rec.ready_to_clean,
        "block_reason": rec.block_reason,
    }


def _near_duplicate_reply(pair: NearDuplicatePair) -> dict:
    return {
        "older_content_id": pair.older_content_id,
        "newer_content_id": pair.newer_content_id,
        "older": _copy_reply(pair.older_file),
        "newer": _copy_reply(pair.newer_file),
        "older_size_bytes": pair.older_file.size_bytes,
        "newer_size_bytes": pair.newer_file.size_bytes,
        "older_revision": pair.older_revision,
        "newer_revision": pair.newer_revision,
        "doc_number": pair.doc_number,
        "older_slides": pair.older_slides,
        "newer_slides": pair.newer_slides,
        "shared_slides": pair.shared_slides,
        "added_slides": int(pair.added_slides or 0),
        "changed_slides": int(pair.changed_slides or 0),
        "removed_slides": int(pair.removed_slides or 0),
        "similarity": pair.similarity,
        "in_library": pair.in_library,
        "summary": pair.summary,
    }


def _savings_reply(report: SavingsReport, *, with_files: bool) -> dict:
    """The savings report as JSON, with the list of files only when asked for."""
    reply = asdict(report)
    files = reply.pop("files")
    if with_files:
        reply["files"] = [saving | {"path": str(saving["path"])} for saving in files]
    return reply


def hit_reply(hit) -> SearchHitReply:
    """A search hit as the page gets it, with where it is in words."""
    return SearchHitReply(**asdict(hit), where=where_of(hit))


NO_INDEX = "Search is not set up in this app: it has no search index."


class _NotSetUp:
    """Stands in for the answer models when the app runs without them."""

    model = "none"

    def decide(self, state: str, questions: dict) -> dict:
        raise AnswersUnavailable("Answers are not set up in this app; it shows the passages found.")

    write = decide
