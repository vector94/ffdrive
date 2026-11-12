import os
import shutil
from pathlib import Path

import psycopg
import psycopg.sql
import pymupdf
import pytest

from samples import VERSION, SampleSet, make_samples
from slimstore.catalogue import Catalogue
from psycopg.conninfo import conninfo_to_dict

from slimstore.db import DatabaseUnavailable, connect, database_url, migrate


@pytest.fixture(scope="session")
def samples(request) -> SampleSet:
    """The generated sample files, cached between test runs in pytest's cache folder."""
    if not shutil.which("ffmpeg") or not (shutil.which("say") or shutil.which("espeak-ng")):
        pytest.skip("the sample files need ffmpeg, and macOS 'say' or espeak-ng to speak their narration")
    return make_samples(request.config.cache.mkdir(f"slimstore-samples-v{VERSION}"))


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
    made on the server SLIMSTORE_DATABASE_URL names, else on the local Docker one."""
    name = f"slimstore_test_{os.getpid()}"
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
    """The test database with every table emptied; SLIMSTORE_DATABASE_URL points at it. Returns the address."""
    with connect(test_database) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT quote_ident(tablename) FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'schema_migrations'")]
        if tables:
            conn.execute(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE")
    monkeypatch.setenv("SLIMSTORE_DATABASE_URL", test_database)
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
