"""The processing queue: one file at a time, in a background thread, files read page by page before recordings."""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.db import DatabaseUnavailable, unreachable_message
from ffdrive.processing.documents import UnreadableDocumentError, process_document
from ffdrive.engines.embeddings.interface import EmbedderUnavailable
from ffdrive.search.vectors import embed_pending
from ffdrive.core.kinds import kind_of
from ffdrive.processing.pdfs import UnreadablePdfError, add_pdf
from ffdrive.processing.recordings import process_recording
from ffdrive.processing.decks import UnreadableDeckError, add_pptx
from ffdrive.processing.shrink_pdf import shrink_pdf
from ffdrive.core.probe import UnreadableMediaError
from ffdrive.core.settings import Settings
from ffdrive.engines import Engines
from ffdrive.storage.relations import run_relations


# What a failed job says, in plain words; the technical reason goes into its detail, for those who want it.
NOT_A_RECORDING = "this file could not be read as a recording: it may be damaged, or still being copied"
NOT_A_PDF = "this PDF could not be read: it may be damaged or password-protected"
NOT_A_DECK = "this PowerPoint file could not be read: it may be damaged, password-protected or saved in an older format"
NOT_READABLE = "this file could not be read: it may be damaged or password-protected"
UNEXPECTED = "processing stopped because of an unexpected problem"
WORDS_ONLY = "searchable by words until the search model is installed"


def find_files(folder: Path) -> tuple[list[Path], list[Path]]:
    """Every file in the folder and its subfolders: those we can process, and the rest. Hidden files are left out."""
    files = sorted(p for p in folder.rglob("*") if p.is_file() and not any(part.startswith(".") for part in
                                                                           p.relative_to(folder).parts))
    return [p for p in files if kind_of(p)], [p for p in files if not kind_of(p)]


@dataclass
class Job:
    id: int
    name: str
    path: str
    kind: str
    status: str = "waiting"  # waiting, working, done, failed
    step: str | None = None
    message: str = ""
    size_before: int | None = None
    size_after: int | None = None
    fraction: float | None = None  # how far the current step is, from 0 to 1, when known
    detail: str = ""  # what the current step is doing, such as "08:12 of 19:34 transcribed"
    started: float | None = None  # seconds since 1970, for the elapsed time
    finished: float | None = None
    level: str = "A"  # for a recording: A, or B to keep the speech as sound


class JobQueue:
    def __init__(self, *, data_dir: Path, out_dir: Path, engines: Engines, database_url: str):
        self.database_url = database_url
        self.embedder = engines.embeddings  # None: no index step
        self.data_dir, self.out_dir = data_dir, out_dir
        self.engines = engines
        self._jobs: list[Job] = []
        self._lock = threading.Lock()
        self._queue: queue.Queue[Job] = queue.Queue()
        self._worker: threading.Thread | None = None

    def add(self, paths: list[Path], level: str = "A") -> list[Job]:
        """Queue files, those read page by page first so recordings can match their pages and slides. Recordings get
        the package level asked for."""
        ordered = sorted(paths, key=lambda p: kind_of(p) == "recording")
        with self._lock:
            added = [Job(len(self._jobs) + n + 1, p.name, str(p), kind_of(p), level=level)
                     for n, p in enumerate(ordered)]
            self._jobs.extend(added)
            for job in added:
                self._queue.put(job)
            if self._worker is None:
                self._worker = threading.Thread(target=self._work, name="ffdrive-worker", daemon=True)
                self._worker.start()
        return added

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [asdict(job) for job in self._jobs]

    def busy(self) -> bool:
        with self._lock:
            return any(job.status in ("waiting", "working") for job in self._jobs)

    def set_settings(self, settings: Settings, *, reload_families: tuple[str, ...] = ()) -> None:
        """Update the engines used for subsequent queued jobs."""
        with self._lock:
            self.engines = self.engines.with_settings(settings, reload_families=reload_families)

    def _set(self, job: Job, **changes) -> None:
        with self._lock:
            for key, value in changes.items():
                setattr(job, key, value)

    def _work(self) -> None:
        while True:
            job = self._queue.get()
            self._set(job, status="working", started=time.time())

            def progress(step, fraction=None, detail="", job=job):
                self._set(job, step=step, fraction=fraction, detail=detail)

            try:
                catalogue = Catalogue.connect(self.database_url)  # one connection per job: an outage fails only that job
                try:
                    self._run(job, catalogue, progress)
                finally:
                    catalogue.close()
            except UnreadableMediaError as e:
                self._set(job, status="failed", message=NOT_A_RECORDING, detail=e.reason, finished=time.time())
            except UnreadablePdfError as e:
                self._set(job, status="failed", message=NOT_A_PDF, detail=e.reason, finished=time.time())
            except UnreadableDeckError as e:
                self._set(job, status="failed", message=NOT_A_DECK, detail=e.reason, finished=time.time())
            except UnreadableDocumentError as e:
                self._set(job, status="failed", message=NOT_READABLE, detail=e.reason, finished=time.time())
            except DatabaseUnavailable as e:
                self._set(job, status="failed", message=str(e), detail="", finished=time.time())
            except psycopg.OperationalError:  # it stopped answering mid-way: never the driver's own words
                self._set(job, status="failed", message=unreachable_message(self.database_url), detail="",
                          finished=time.time())
            except Exception as e:  # shown on the page; the queue carries on with the next file
                self._set(job, status="failed", message=UNEXPECTED, detail=f"{type(e).__name__}: {e}",
                          finished=time.time())

    def _run(self, job: Job, catalogue: Catalogue, progress) -> None:
        with self._lock:
            engines = self.engines
        path = Path(job.path)
        if job.kind == "pdf":
            self._set(job, step="pages", fraction=0.0)
            ids = add_pdf(catalogue, path, progress=lambda f, job=job: self._set(job, fraction=f))
            self._set(job, step="package", fraction=0.0)  # its smaller copy, kept only when it loses nothing
            content_id = catalogue.get_slide(ids[0]).origin_source_id if ids else None
            report = shrink_pdf(catalogue, content_id, self.out_dir,
                                progress=lambda f, job=job: self._set(job, fraction=f)) if ids else None
            pages = f"{len(ids)} page{'' if len(ids) == 1 else 's'}"
            done = {"message": pages if report else f"{pages}, kept as it is", "size_before": path.stat().st_size,
                    "size_after": report.after_bytes if report else None}
        elif job.kind == "pptx":
            self._set(job, step="slides", fraction=0.0)
            ids = add_pptx(catalogue, path, data_dir=self.data_dir,
                           progress=lambda f, job=job: self._set(job, fraction=f), engines=engines)
            content_id = catalogue.get_slide(ids[0]).origin_source_id if ids else None
            done = {"message": f"{len(ids)} slides", "size_before": path.stat().st_size}
        elif job.kind in ("document", "image"):
            self._set(job, step="pages", fraction=0.0)
            report = process_document(path, catalogue=catalogue, data_dir=self.data_dir, out_dir=self.out_dir,
                                      progress=lambda f, job=job: self._set(job, fraction=f),
                                      engines=engines)
            content_id = report.content_id
            done = {"message": f"{report.pages} page{'' if report.pages == 1 else 's'}",
                    "size_before": report.package.before_bytes}
        else:
            report = process_recording(path, catalogue=catalogue, data_dir=self.data_dir,
                                       out_dir=self.out_dir, engines=engines, progress=progress,
                                       level=job.level)
            content_id = _added_as(catalogue, path)
            done = {"size_before": report.before_bytes, "size_after": report.after_bytes}
        if self.embedder is not None and content_id is not None:
            self._set(job, step="index", fraction=0.0, detail="")  # vectors, so it is found by meaning too
            try:
                embed_pending(catalogue, self.embedder, self.data_dir, content_id=content_id,
                              progress=lambda f, job=job: self._set(job, fraction=f))
            except EmbedderUnavailable:  # never a failure: its pieces are already searchable by their words
                done["message"] = f"{done['message']}; {WORDS_ONLY}" if done.get("message") else WORDS_ONLY
            except Exception as error:  # the file is processed and searchable by its words: say what went wrong
                note = f"search vectors could not be made ({type(error).__name__}: {error}); searchable by words"
                done["message"] = f"{done['message']}; {note}" if done.get("message") else note
        try:
            run_relations(catalogue, datetime.now(UTC))
        except Exception as error:
            note = f"relations could not be worked out ({type(error).__name__}: {error})"
            done["message"] = f"{done['message']}; {note}" if done.get("message") else note
        self._set(job, status="done", **done)
        self._set(job, fraction=1.0, detail="", finished=time.time())


def _added_as(catalogue: Catalogue, path: Path) -> int | None:
    """The content a file was added for processing as: its row in the app's place."""
    row = catalogue.connection.execute(
        "SELECT f.content_id FROM files f JOIN places p ON p.id = f.place_id WHERE p.kind = 'app' AND f.path = %s",
        (str(path.resolve()),)).fetchone()
    return row[0] if row else None
