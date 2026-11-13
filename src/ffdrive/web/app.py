"""The app's web server: a JSON API and one page, on this laptop only."""

from __future__ import annotations

import getpass
import os
import shutil
import time
from collections.abc import Iterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ffdrive.cleanup.propose import refresh_proposals
from ffdrive.core.kinds import PAGED_KINDS, content_kind, kind_of
from ffdrive.core.models import PRESENT_STATES, DuplicateGroup, FileRow, PlaceKind, SavingsReport, ScanReport, SourceRecord
from ffdrive.db import connection as db
from ffdrive.db.catalogue import Catalogue, SourceInUseError
from ffdrive.db.inventory import Inventory, PlaceRefused, ScanRunningError, UnknownPlaceError
from ffdrive.db.outbox import waiting_count
from ffdrive.engines import Engines, configured
from ffdrive.engines.answers.interface import AnswersUnavailable
from ffdrive.processing.library import (deck_document, delete_results, diff_reply, item_row, list_items,
                                        recording_document, slide_picture, version_info)
from ffdrive.processing.package import AUDIO, find_package
from ffdrive.processing.versions import diff_versions, related_to, version_order
from ffdrive.relations.access import principals_for
from ffdrive.relations.graph import NotVisible, neighbourhood, search_files
from ffdrive.relations.relations import run_relations
from ffdrive.search.ask import answer_question, log_search, question_trace
from ffdrive.search.outbox import IndexWorker
from ffdrive.search.search import SearchFilters, SearchUnavailable, search_pieces, where_of
from ffdrive.search.vectors import meaning_status
from ffdrive.storage.duplicates import find_duplicates
from ffdrive.storage.importance import record_opening
from ffdrive.storage.savings import savings_report
from ffdrive.storage.scan import forget_place, scan_place, why_not_scanned
from ffdrive.storage.tree import folder_files, place_trees
from ffdrive.storage.upload import Upload, UploadRefused, browse_path, inspect_path, upload_to_place
from ffdrive.web.cleanup import CleanupRunner, cleanup_router
from ffdrive.web.jobs import JobQueue, find_files
from ffdrive.web.settings import AutoScanRunner, settings_router
from ffdrive.web.schemas import (AddReply, AskReply, AskRequest, BrowseReply, DeleteReply, Document,
                                 DuplicateGroupReply, FileLeafReply, ForgetReply, GraphReply, Health, JobReply,
                                 LibraryItem, LogEntry, PathInspectReply, PlaceTotals, PlaceTreeReply, QuestionTrace,
                                 RelatedReply, RelationRunReply, RelationSearchReply, SavingsReply, ScanReply,
                                 SearchHitReply, SearchReply, SearchRequest, UploadReply, VersionDiffReply, ViewerReply)

UI_BUILD = Path(__file__).resolve().parents[3] / "frontend" / "dist"  # built from frontend/ and committed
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
               auto_scan_every_s: float = 60.0) -> FastAPI:
    """The app, with `engines`, else those ffdrive.toml chooses. A search part given as None is off: with no search
    model (engines.embeddings), processing has no index step; with no answer models (engines.answers), a question gets
    the passages found and why there is no answer; with no search index (engines.search_index), nothing keeps it in
    step and search answers 503. Whoever uses the app searches as `principals` by default; `view_as` on this laptop
    previews another viewer's access list. "*" (open to everyone) is always among them. While the app runs, the
    clean-up marks that are due are carried out every `cleanup_every_s` seconds, and places with scheduled scans are
    checked every `auto_scan_every_s` seconds."""
    principals = frozenset(principals) | {"*"}
    data_dir, out_dir = Path(data_dir).resolve(), Path(out_dir).resolve()
    engines = engines or configured()
    engines.check()  # an engine named in ffdrive.toml that has no folder stops the app at once
    embedder = engines.embeddings
    answers = engines.answers
    index = engines.search_index
    decision = answers.decision if answers is not None else _NotSetUp()  # questions still get the passages found
    writer = answers.writer if answers is not None else _NotSetUp()
    url = database_url or db.database_url()
    Catalogue.open(url).close()  # create the tables before any request reads them
    jobs = JobQueue(data_dir=data_dir, out_dir=out_dir, engines=engines, database_url=url)
    worker = IndexWorker(url, index) if index is not None else None
    runner = CleanupRunner(url, data_dir, cleanup_every_s, engines.shrink)  # carries out the marks that are due
    auto_scanner = AutoScanRunner(url, auto_scan_every_s, may_scan=lambda: not jobs.busy())

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if worker is not None:
            worker.start()
        runner.start()
        auto_scanner.start()
        try:
            yield
        finally:
            auto_scanner.stop()
            runner.stop()
            if worker is not None:
                worker.stop()

    app = FastAPI(title="ffdrive", docs_url=None, redoc_url=None, lifespan=lifespan)
    # Only this laptop's own names: a web page elsewhere could otherwise point its name at 127.0.0.1 (DNS rebinding).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_NAMES)

    @app.middleware("http")
    async def only_this_laptops_pages(request: Request, call_next):
        """A web page anywhere can make the browser post a form to 127.0.0.1 without asking first. So anything that
        changes something must come from a page on this laptop. No Origin: not a page, such as the command line."""
        origin = request.headers.get("origin")
        if request.method not in ("GET", "HEAD", "OPTIONS") and origin is not None \
                and urlsplit(origin).hostname not in LOCAL_NAMES:
            return JSONResponse({"detail": "only pages on this laptop can change ffdrive"}, status_code=403)
        return await call_next(request)
    app.mount("/assets", StaticFiles(directory=UI_BUILD / "assets", check_dir=False), name="assets")

    def catalogue() -> Iterator[Catalogue]:
        cat = Catalogue.connect(url)  # one connection per request, closed when it ends; the tables exist already
        try:
            yield cat
        finally:
            cat.close()

    app.include_router(cleanup_router(catalogue, data_dir, engines.shrink))
    app.include_router(settings_router(catalogue))

    @app.exception_handler(db.DatabaseUnavailable)
    def database_unavailable(request: Request, error: db.DatabaseUnavailable) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=503)  # the plain message db.py builds

    @app.exception_handler(db.ConnectionLost)
    def connection_lost(request: Request, error: db.ConnectionLost) -> JSONResponse:
        # The same plain message; never the driver's own words, which can hold details of the connection.
        return JSONResponse({"detail": db.unreachable_message(url)}, status_code=503)

    @app.get("/", include_in_schema=False)
    def page():
        index = UI_BUILD / "index.html"
        if not index.exists():  # a build that failed half-way leaves the folder empty
            return PlainTextResponse(
                "The app's page is not built: run npm --prefix frontend ci && npm --prefix frontend run build",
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
                         "meaning": "ok" if meaning_ok else "off", "meaning_message": meaning_message}
        try:
            with db.connect(url) as conn:
                waiting = waiting_count(conn)
        except db.DatabaseUnavailable as error:
            return Health(postgres="down", message=str(error), index_waiting=0, **services_part)  # db.py's words
        except (db.DriverError, OSError):
            return Health(postgres="down", message=db.unreachable_message(url), index_waiting=0, **services_part)
        return Health(postgres="ok", message="The database is running.", index_waiting=waiting, **services_part)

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
        except UploadRefused as e:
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
               modified: Annotated[list[int] | None, Form()] = None,
               place: Annotated[str, Form()] = "", folder: Annotated[str, Form()] = "",
               paths: Annotated[list[str] | None, Form()] = None,
               important: Annotated[list[int] | None, Form()] = None,
               cat: Catalogue = Depends(catalogue)):
        """Save the files sent and queue them. Without `place`, files go into `data/uploads`; with `place`, they are
        written into the chosen folder of that scanned place, recorded in the catalogue, and marked important when
        ticked. `modified` gives each file's own modified time, in milliseconds as browsers give it, in the same
        order."""
        modified = modified or []
        if place.strip():
            if jobs.busy():
                raise HTTPException(409, "wait until processing has finished")
            chosen_paths = paths or []
            important_indexes = set(important or [])
            entries = [
                Upload(chosen_paths[index] if index < len(chosen_paths) and chosen_paths[index]
                       else (file.filename or ""),
                       file.file, index in important_indexes,
                       modified[index] if index < len(modified) else None)
                for index, file in enumerate(files)
            ]
            try:
                report = upload_to_place(cat, place.strip(), folder, entries)
            except UnknownPlaceError as e:
                raise HTTPException(404, str(e)) from None
            except ScanRunningError as e:
                raise HTTPException(409, why_not_scanned(e)) from None
            except UploadRefused as e:
                raise HTTPException(422, str(e)) from None
            except OSError as e:
                raise HTTPException(400, why_not_scanned(e)) from None
            now = datetime.now(UTC)
            refresh_proposals(cat, now)
            run_relations(cat, now)
            queued = jobs.add([path for path in report.saved if kind_of(path)], level=level)
            return {
                "queued": [job.name for job in queued],
                "place": report.place_name,
                "folder": str(report.folder),
                "saved": [str(path) for path in report.saved],
                "skipped_by_rule": [{"path": str(path), "rule": rule} for path, rule in report.skipped],
            }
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
        return {"queued": [job.name for job in jobs.add(saved, level=level)], "saved": [str(p) for p in saved]}

    @app.get("/api/jobs", response_model=list[JobReply])
    def job_list():
        return jobs.snapshot()

    @app.get("/api/items", response_model=list[LibraryItem])
    def library(response: Response, limit: int | None = Query(None, ge=1), offset: int = Query(0, ge=0),
                cat: Catalogue = Depends(catalogue)):
        return _page(list_items(cat, out_dir), response, limit, offset)

    @app.get("/api/items/{item_id}", response_model=Document)
    def document(item_id: int, cat: Catalogue = Depends(catalogue)):
        try:
            kind = cat.source(item_id).kind
        except KeyError:
            raise HTTPException(404, "not in the library") from None
        record_opening(cat, item_id, getpass.getuser(), datetime.now(UTC))
        document = deck_document(cat, item_id) if kind in PAGED_KINDS else recording_document(cat, item_id)
        return document | {"item": item_row(cat, item_id, out_dir)}  # for the viewer's header

    def known_item(cat: Catalogue, item_id: int) -> SourceRecord:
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

    def effective_principals(cat: Catalogue, view_as: str | None) -> frozenset[str]:
        if view_as is not None and view_as.strip():
            return principals_for(cat, view_as.strip())
        return principals

    def viewer_principals(cat: Catalogue, viewer: str | None) -> tuple[str, frozenset[str]]:
        if viewer is not None and viewer.strip():
            who = viewer.strip()
            return who, principals_for(cat, who)
        who = getpass.getuser()
        return who, principals | principals_for(cat, who)

    @app.get("/api/viewer", response_model=ViewerReply)
    def viewer_route():
        return {"viewer": getpass.getuser()}

    @app.get("/api/relations/files", response_model=RelationSearchReply)
    def relation_files_route(q: str = "", viewer: str | None = None, limit: int = Query(50, ge=1, le=200),
                             cat: Catalogue = Depends(catalogue)):
        who, allowed = viewer_principals(cat, viewer)
        hits = search_files(cat, q, allowed, limit=limit)
        return {"viewer": who, "query": q.strip(), "hits": [asdict(hit) for hit in hits]}

    @app.get("/api/relations/graph", response_model=GraphReply)
    def relation_graph_route(file: int, viewer: str | None = None, keep: list[int] = Query([]),
                             cat: Catalogue = Depends(catalogue)):
        who, allowed = viewer_principals(cat, viewer)
        try:
            graph = neighbourhood(cat, file, allowed, keep=keep)
        except NotVisible as hidden:
            raise HTTPException(404, str(hidden)) from None
        return {"viewer": who, "focus": graph.focus, "nodes": [asdict(node) for node in graph.nodes],
                "edges": [asdict(edge) for edge in graph.edges]}

    @app.post("/api/relations/run", response_model=RelationRunReply)
    def relation_run_route(cat: Catalogue = Depends(catalogue)):
        return asdict(run_relations(cat, datetime.now(UTC)))

    @app.post("/api/search", response_model=SearchReply)
    def search_route(request: SearchRequest, cat: Catalogue = Depends(catalogue)):
        """Passages for anything typed, with where each one is; only from files the viewer may open."""
        if not request.query.strip():
            raise HTTPException(400, "type something to search for")
        if index is None:
            raise HTTPException(503, NO_INDEX)
        active = effective_principals(cat, request.view_as)
        filters = SearchFilters(places=request.places, kinds=request.kinds, after=request.after,
                                before=request.before, include_older_versions=request.include_older_versions)
        started = time.monotonic()
        try:
            result = search_pieces(cat, index, embedder, request.query, principals=active,
                                   filters=filters, limit=request.limit)
        except SearchUnavailable as e:
            raise HTTPException(503, str(e)) from None
        trace_id = log_search(cat, request.query, active, result, started)
        return SearchReply(hits=[hit_reply(hit) for hit in result.hits], steps=result.steps, trace_id=trace_id)

    @app.post("/api/ask", response_model=AskReply)
    def ask_route(request: AskRequest, cat: Catalogue = Depends(catalogue)):
        """An answer built only from passages, with its sources; or nothing found; or, without the models, the
        passages and how to start them."""
        if not request.question.strip():
            raise HTTPException(400, "type a question")
        if index is None:
            raise HTTPException(503, NO_INDEX)
        active = effective_principals(cat, request.view_as)
        filters = SearchFilters(places=request.places, kinds=request.kinds, after=request.after,
                                before=request.before, include_older_versions=request.include_older_versions)
        try:
            answer = answer_question(cat, index, embedder, request.question, principals=active,
                                     decision=decision, writer=writer, filters=filters)
        except SearchUnavailable as e:
            raise HTTPException(503, str(e)) from None
        return AskReply(status=answer.status, text=answer.text, citations=[asdict(c) for c in answer.citations],
                        hits=[hit_reply(hit) for hit in answer.hits], trace_id=answer.trace_id,
                        message=answer.message)

    @app.get("/api/questions/{trace_id}", response_model=QuestionTrace)
    def question_route(trace_id: str, view_as: str | None = None, cat: Catalogue = Depends(catalogue)):
        """How a search or an answer was found, step by step; never one that showed a file the caller may not
        open."""
        trace = question_trace(cat, trace_id, principals=effective_principals(cat, view_as))
        if trace is None:
            raise HTTPException(404, "no such question")
        return trace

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
            removed = forget_place(cat, name)  # the catalogue's rows only, never a file on disk
        except UnknownPlaceError as e:
            raise HTTPException(404, str(e)) from None
        except ScanRunningError as e:
            raise HTTPException(409, str(e)) from None
        refresh_proposals(cat, datetime.now(UTC))
        return {"forgotten": name, "files": removed}

    @app.get("/api/duplicates", response_model=list[DuplicateGroupReply])
    def duplicates(response: Response, limit: int | None = Query(None, ge=1), offset: int = Query(0, ge=0),
                   cat: Catalogue = Depends(catalogue)):
        return _page([_group_reply(group) for group in find_duplicates(cat)], response, limit, offset)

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
