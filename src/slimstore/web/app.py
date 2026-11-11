"""The app's web server: a JSON API and one page, on this laptop only."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import cv2
import pymupdf
from fastapi import Depends, FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from slimstore import db
from slimstore.catalogue import Catalogue, SourceInUseError
from slimstore.kinds import kind_of
from slimstore.library import delete_results, list_items, pdf_document, recording_document
from slimstore.pdfs import render_page
from slimstore.pipeline import Transcriber
from slimstore.transcribe import DEFAULT_MODEL, transcribe_isolated
from slimstore.web.jobs import JobQueue, find_files

STATIC = Path(__file__).parent / "static"


class AddRequest(BaseModel):
    path: str


def create_app(*, data_dir: Path, out_dir: Path, model_name: str = DEFAULT_MODEL,
               transcriber: Transcriber = transcribe_isolated, database_url: str | None = None) -> FastAPI:
    data_dir, out_dir = Path(data_dir).resolve(), Path(out_dir).resolve()
    url = database_url or db.database_url()
    Catalogue.open(url).close()  # create the tables before any request reads them
    jobs = JobQueue(data_dir=data_dir, out_dir=out_dir, model_name=model_name, transcriber=transcriber,
                    database_url=url)
    app = FastAPI(title="Slimstore", docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def catalogue() -> Iterator[Catalogue]:
        cat = Catalogue.connect(url)  # one connection per request, closed when it ends; the tables exist already
        try:
            yield cat
        finally:
            cat.close()

    @app.get("/", include_in_schema=False)
    def page():
        return FileResponse(STATIC / "index.html")

    @app.post("/api/add")
    def add(request: AddRequest):
        path = Path(request.path).expanduser()
        if path.is_dir():
            found, skipped = find_files(path)
        elif path.is_file():
            found, skipped = ([path], []) if kind_of(path) else ([], [path])
        else:
            raise HTTPException(400, f"no such file or folder: {request.path}")
        queued = jobs.add([p.resolve() for p in found])
        return {"queued": [job.name for job in queued], "skipped": [p.name for p in skipped]}

    @app.post("/api/upload")
    def upload(files: list[UploadFile]):
        uploads = data_dir / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        saved = []
        for file in files:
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
            saved.append(target)
        return {"queued": [job.name for job in jobs.add(saved)]}

    @app.get("/api/jobs")
    def job_list():
        return jobs.snapshot()

    @app.get("/api/items")
    def library(cat: Catalogue = Depends(catalogue)):
        return list_items(cat, out_dir)

    @app.get("/api/items/{item_id}")
    def document(item_id: int, cat: Catalogue = Depends(catalogue)):
        try:
            kind = cat.source(item_id).kind
        except KeyError:
            raise HTTPException(404, "not in the library") from None
        return pdf_document(cat, item_id) if kind == "pdf" else recording_document(cat, item_id)

    @app.delete("/api/items/{item_id}")
    def delete(item_id: int, cat: Catalogue = Depends(catalogue)):
        if jobs.busy():
            raise HTTPException(409, "wait until processing has finished")
        try:
            delete_results(cat, item_id, data_dir=data_dir, out_dir=out_dir)
        except KeyError:
            raise HTTPException(404, "not in the library") from None
        except SourceInUseError as e:
            raise HTTPException(409, f"recordings still show its pages: {', '.join(e.users)}") from None
        return {"deleted": item_id}

    @app.get("/api/slides/{slide_id}/image")
    def slide_image(slide_id: int, cat: Catalogue = Depends(catalogue)):
        try:
            slide = cat.get_slide(slide_id)
        except KeyError:
            raise HTTPException(404, "no such slide") from None
        if slide.image_path is not None and slide.image_path.exists():
            return FileResponse(slide.image_path, media_type="image/webp")
        if slide.page_number is None:
            raise HTTPException(404, "no picture for this slide")
        cached = data_dir / "pages" / f"{slide_id}.png"
        if not cached.exists():
            pdf = cat.source_path(slide.origin_source_id)
            if not pdf.exists():
                raise HTTPException(404, f"the PDF is gone: {pdf}")
            with pymupdf.open(pdf) as doc:
                picture = render_page(doc[slide.page_number - 1], 960)
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_bytes(cv2.imencode(".png", picture)[1].tobytes())
        return FileResponse(cached, media_type="image/png")

    @app.get("/api/thumbnails/{name}")
    def thumbnail(name: str):
        path = data_dir / "thumbnails" / name
        if Path(name).name != name or name.startswith(".") or not path.is_file():
            raise HTTPException(404, "no such thumbnail")
        return FileResponse(path, media_type="image/webp")

    return app
