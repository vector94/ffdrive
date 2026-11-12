import os
from contextlib import contextmanager
from importlib import resources

import psycopg
import pytest
from psycopg.sql import SQL, Identifier

from slimstore.db import DEFAULT_DATABASE_URL, connect, migrate


@contextmanager
def catalogue_before(version: str):
    """一个只迁移到 `version` 号之前的数据库，就像那一次迁移之前的 catalogue。给出它的地址。"""
    name = f"slimstore_upgrade_{os.getpid()}"
    base, _, _ = DEFAULT_DATABASE_URL.rpartition("/")
    admin = connect(f"{base}/postgres")
    admin.execute(SQL("CREATE DATABASE {}").format(Identifier(name)))
    try:
        with connect(f"{base}/{name}") as conn:
            conn.execute("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, "
                         "applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
            for file in sorted(resources.files("slimstore").joinpath("migrations").iterdir(), key=lambda f: f.name):
                if file.name < version:
                    conn.execute(file.read_text(encoding="utf-8"))
                    conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (file.name,))
        yield f"{base}/{name}"
    finally:
        admin.execute(SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(Identifier(name)))
        admin.close()


def test_a_pptx_content_becomes_a_document_and_only_the_new_kinds_are_allowed(test_database):
    with catalogue_before("004") as url, connect(url) as conn:
        conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, 'pptx', 9)", ("a" * 64,))
        assert migrate(conn) == ["004_documents.sql", "005_content_fingerprint.sql"]
        assert conn.execute("SELECT kind FROM contents").fetchall() == [("document",)]
        for n, kind in enumerate(("pdf", "document", "image", "recording", "other")):
            conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, %s, 1)", (str(n) * 64, kind))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, 'pptx', 9)", ("b" * 64,))


def test_contents_from_before_the_fingerprint_have_none_until_the_next_scan(test_database):
    with catalogue_before("005") as url, connect(url) as conn:
        conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, 'pdf', 9)", ("a" * 64,))
        assert migrate(conn) == ["005_content_fingerprint.sql"]
        assert conn.execute("SELECT content_sha256, content_method, left_out, content_note FROM contents").fetchall() \
            == [(None, None, {}, None)]


def test_figures_have_a_table_of_their_own(test_database):
    with connect(test_database) as conn:
        columns = [r[0] for r in conn.execute("SELECT column_name FROM information_schema.columns "
                                              "WHERE table_name = 'figures' ORDER BY ordinal_position")]
    assert columns == ["id", "content_id", "page_number", "image_path", "width", "height", "bbox"]
