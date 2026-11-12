import os
from importlib import resources

import psycopg
import pytest
from psycopg.sql import SQL, Identifier

from slimstore.db import DEFAULT_DATABASE_URL, connect, migrate


@pytest.fixture
def catalogue_before_documents(test_database):
    """一个只迁移到 003 号的数据库，就像加入新文件类型之前的 catalogue。返回它的地址。"""
    name = f"slimstore_upgrade_{os.getpid()}"
    base, _, _ = DEFAULT_DATABASE_URL.rpartition("/")
    admin = connect(f"{base}/postgres")
    admin.execute(SQL("CREATE DATABASE {}").format(Identifier(name)))
    try:
        with connect(f"{base}/{name}") as conn:
            conn.execute("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, "
                         "applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
            for file in sorted(resources.files("slimstore").joinpath("migrations").iterdir(), key=lambda f: f.name):
                if file.name < "004":
                    conn.execute(file.read_text(encoding="utf-8"))
                    conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (file.name,))
        yield f"{base}/{name}"
    finally:
        admin.execute(SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(Identifier(name)))
        admin.close()


def test_a_pptx_content_becomes_a_document_and_only_the_new_kinds_are_allowed(catalogue_before_documents):
    with connect(catalogue_before_documents) as conn:
        conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, 'pptx', 9)", ("a" * 64,))
        assert migrate(conn) == ["004_documents.sql"]
        assert conn.execute("SELECT kind FROM contents").fetchall() == [("document",)]
        for n, kind in enumerate(("pdf", "document", "image", "recording", "other")):
            conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, %s, 1)", (str(n) * 64, kind))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, 'pptx', 9)", ("b" * 64,))


def test_figures_have_a_table_of_their_own(test_database):
    with connect(test_database) as conn:
        columns = [r[0] for r in conn.execute("SELECT column_name FROM information_schema.columns "
                                              "WHERE table_name = 'figures' ORDER BY ordinal_position")]
    assert columns == ["id", "content_id", "page_number", "image_path", "width", "height", "bbox"]
