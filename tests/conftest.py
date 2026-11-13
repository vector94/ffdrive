import os
import shutil
from pathlib import Path

import psycopg
import psycopg.sql
import pymupdf
import pytest

from samples import DOCUMENTS_VERSION, VERSION, XPS_FONT, DocumentSet, SampleSet, make_documents, make_samples
from ffdrive.core.catalogue import Catalogue
from psycopg.conninfo import conninfo_to_dict

from ffdrive.core.db import DatabaseUnavailable, connect, database_url, migrate


@pytest.fixture(scope="session")
def samples(request) -> SampleSet:
    """The generated sample files, cached between test runs in pytest's cache folder."""
    if not shutil.which("ffmpeg") or not (shutil.which("say") or shutil.which("espeak-ng")):
        pytest.skip("the sample files need ffmpeg, and macOS 'say' or espeak-ng to speak their narration")
    return make_samples(request.config.cache.mkdir(f"ffdrive-samples-v{VERSION}"))


@pytest.fixture(scope="session")
def documents(request, samples) -> DocumentSet:
    """A sample of each kind of document and picture, cached between test runs in pytest's cache folder. Made with
    LibreOffice; the MOBI sample also needs Calibre, and is left out without it."""
    from ffdrive.engines.converter.libreoffice.convert import find_soffice

    if find_soffice() is None:
        pytest.skip("the document samples need LibreOffice")
    if XPS_FONT is None:
        pytest.skip("the XPS sample needs a font file: Arial (macOS) or DejaVu Sans (Linux)")
    return make_documents(request.config.cache.mkdir(f"ffdrive-documents-v{DOCUMENTS_VERSION}"), samples.pdf)


@pytest.fixture
def locked_pdf(samples, tmp_path):
    """Roadmap.pdf saved with AES-256 and a password needed to open it."""
    path = tmp_path / "Locked roadmap.pdf"
    with pymupdf.open(samples.pdf) as doc:
        doc.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner")
    return path


@pytest.fixture
def no_libreoffice(monkeypatch):
    """A laptop without LibreOffice, under any of its names or in any of its folders: every other program is found."""
    real = shutil.which

    def which(name, *args, **kwargs):
        lowered = str(name).lower()
        return None if "soffice" in lowered or "libreoffice" in lowered else real(name, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", which)


@pytest.fixture(scope="session")
def test_database():
    """A throwaway database, made and migrated once per test run and dropped at the end. Returns its address. It is
    made on the server FFDRIVE_DATABASE_URL names, else on the local Docker one."""
    name = f"ffdrive_test_{os.getpid()}"
    base, _, _ = database_url().rpartition("/")
    try:
        admin = connect(f"{base}/postgres")
    except DatabaseUnavailable as error:
        pytest.exit(str(error), returncode=1)
    admin.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(name)))
    url = f"{base}/{name}"
    try:
        with connect(url) as conn:
            migrate(conn)
        yield url
    finally:
        admin.execute(psycopg.sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(psycopg.sql.Identifier(name)))
        admin.close()


@pytest.fixture
def db(test_database, monkeypatch) -> str:
    """The test database with every table emptied; FFDRIVE_DATABASE_URL points at it. Returns the address."""
    with connect(test_database) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT quote_ident(tablename) FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'schema_migrations'")]
        if tables:
            conn.execute(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE")
    monkeypatch.setenv("FFDRIVE_DATABASE_URL", test_database)
    return test_database


@pytest.fixture
def cat(db):
    """A catalogue on the emptied test database, closed after the test."""
    catalogue = Catalogue.open(db)
    yield catalogue
    catalogue.close()


def unreachable(url: str) -> str:
    """The plain message for the database at `url` when it cannot be reached, as the app and the command line say it."""
    parts = conninfo_to_dict(url)
    return (f"cannot reach the database at {parts.get('host', 'localhost')}:{parts.get('port', 5432)}; "
            "start it with `docker compose up -d postgres`")


def place_with(folder: Path, *files: Path, notes: str | None = None) -> Path:
    """A folder to scan: a copy of each file, notes.txt with the given text, and an empty .DS_Store."""
    folder.mkdir(parents=True, exist_ok=True)
    for file in files:
        shutil.copy(file, folder / file.name)
    if notes is not None:
        (folder / "notes.txt").write_text(notes)
    (folder / ".DS_Store").touch()
    return folder


SEARCH_URL = os.environ.get("FFDRIVE_OPENSEARCH_URL", "http://127.0.0.1:9200")  # read before any test changes it
NOWHERE = "http://127.0.0.1:9"  # nothing listens there


@pytest.fixture(autouse=True)
def _no_real_search(monkeypatch):
    """No test reaches the real search index: commands that bring it up to date find nothing listening, unless the
    test asks for os_target."""
    monkeypatch.setenv("FFDRIVE_OPENSEARCH_URL", NOWHERE)
    monkeypatch.setenv("FFDRIVE_OLLAMA_URL", NOWHERE)  # nor the real language models


@pytest.fixture(scope="session")
def _opensearch():
    """One throwaway search index and pipeline per test run, deleted at the end; never the real ones."""
    from ffdrive.opensearch_index import IndexTarget, ensure_index, ensure_pipeline
    from ffdrive.services import START_OPENSEARCH, opensearch_status

    previous = os.environ.get("FFDRIVE_OPENSEARCH_URL")
    os.environ["FFDRIVE_OPENSEARCH_URL"] = SEARCH_URL
    try:
        running = opensearch_status()[0]
    finally:
        os.environ.pop("FFDRIVE_OPENSEARCH_URL") if previous is None else os.environ.update(FFDRIVE_OPENSEARCH_URL=previous)
    if not running:
        pytest.skip(f"OpenSearch is not running: {START_OPENSEARCH}")
    target = IndexTarget.connect(SEARCH_URL, index=f"ffdrive_pieces_test_{os.getpid()}", pipeline=f"ffdrive_rrf_test_{os.getpid()}")
    ensure_index(target)
    ensure_pipeline(target)
    yield target
    target.client.indices.delete(index=target.index, ignore=[404])
    target.client.transport.perform_request("DELETE", f"/_search/pipeline/{target.pipeline}")


@pytest.fixture
def os_target(_opensearch, monkeypatch):
    """The throwaway index, emptied; commands run in the test reach it, not the real one."""
    _opensearch.client.delete_by_query(index=_opensearch.index, body={"query": {"match_all": {}}}, refresh=True,
                                       conflicts="proceed")
    monkeypatch.setenv("FFDRIVE_OPENSEARCH_URL", SEARCH_URL)
    monkeypatch.setenv("FFDRIVE_OPENSEARCH_INDEX", _opensearch.index)
    monkeypatch.setenv("FFDRIVE_OPENSEARCH_PIPELINE", _opensearch.pipeline)
    return _opensearch


class FakeDecision:
    """The decision model, answering as told and remembering what it was shown."""

    def __init__(self, supports: float = 0.9, extra: str = "none"):
        self.supports, self.extra, self.states = supports, extra, []

    def decide(self, state: str, questions: dict) -> dict:
        self.states.append(state)
        answers = {}
        if "supports_answer" in questions:
            answers["supports_answer"] = {"type": "noul", "noul": self.supports}
        if "needs_another_search" in questions:
            answers["needs_another_search"] = {"type": "choice", "choice": self.extra, "confidence": 1.0,
                                               "probabilities": {"none": 0.0, "one": 0.0, "two": 0.0} | {self.extra: 1.0}}
        return answers


class FakeWriter:
    """The writing model: always the same reply, and every call remembered."""

    def __init__(self, reply: str):
        self.reply, self.calls = reply, []

    def write(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        return self.reply


@pytest.fixture
def fake_decision():
    return FakeDecision


@pytest.fixture
def fake_writer():
    return FakeWriter
