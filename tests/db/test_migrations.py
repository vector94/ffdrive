import os
from contextlib import contextmanager
from importlib import resources

import psycopg
import pytest
from psycopg.sql import SQL, Identifier

from ffdrive.db.connection import connect, database_url, migrate


@contextmanager
def catalogue_before(version: str):
    """A database migrated only up to the migration numbered `version`, as the catalogue was before it; gives its
    address. Made on the server FFDRIVE_DATABASE_URL names, else on the local Docker one."""
    name = f"ffdrive_upgrade_{os.getpid()}"
    base, _, _ = database_url().rpartition("/")
    admin = connect(f"{base}/postgres")
    admin.execute(SQL("CREATE DATABASE {}").format(Identifier(name)))
    try:
        with connect(f"{base}/{name}") as conn:
            conn.execute("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, "
                         "applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
            for file in sorted(resources.files("ffdrive.db").joinpath("migrations").iterdir(), key=lambda f: f.name):
                if file.name < version:
                    conn.execute(file.read_text(encoding="utf-8"))
                    conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (file.name,))
        yield f"{base}/{name}"
    finally:
        admin.execute(SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(Identifier(name)))
        admin.close()


def migrations_from(version: str) -> list[str]:
    """The names of the migration numbered `version` and of every later one, in order."""
    return sorted(file.name for file in resources.files("ffdrive.db").joinpath("migrations").iterdir()
                  if file.name.endswith(".sql") and file.name >= version)


def test_documents_and_pictures_become_kinds_and_a_deck_stays_a_deck(test_database):
    with catalogue_before("007") as url, connect(url) as conn:
        conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, 'pptx', 9)", ("a" * 64,))
        applied = migrate(conn)
        assert applied[:3] == ["007_documents.sql", "008_content_fingerprint.sql", "009_cleanup.sql"]
        assert applied == migrations_from("007")
        assert conn.execute("SELECT kind FROM contents").fetchall() == [("pptx",)]
        for n, kind in enumerate(("pdf", "pptx", "document", "image", "recording", "other")):
            conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, %s, 1)", (str(n) * 64, kind))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, 'spreadsheet', 9)", ("b" * 64,))


def test_contents_from_before_the_fingerprint_have_none_until_the_next_scan(test_database):
    with catalogue_before("008") as url, connect(url) as conn:
        conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, 'pdf', 9)", ("a" * 64,))
        assert migrate(conn) == migrations_from("008")
        assert conn.execute(
            "SELECT content_sha256, content_method, left_out, content_note, media_info FROM contents"
        ).fetchall() == [(None, None, {}, None, None)]


def test_a_file_has_at_most_one_unfinished_clean_up_mark(test_database):
    with catalogue_before("010") as url, connect(url) as conn:
        place = conn.execute("INSERT INTO places (name, kind, root) VALUES ('Team site', 'folder', '/t') "
                             "RETURNING id").fetchone()[0]
        file = conn.execute("INSERT INTO files (place_id, path, size_bytes) VALUES (%s, '/t/a.pdf', 1) RETURNING id",
                            (place,)).fetchone()[0]
        mark = ("INSERT INTO cleanup_marks (file_id, path, place_name, size_bytes, action, why, reason, effects, "
                "freed_bytes, freed_estimated, status, proposed_by) VALUES (%s, '/t/a.pdf', 'Team site', 1, 'delete', "
                "'empty', 'an empty file', 'nothing', 0, false, %s, 'ffdrive')")
        conn.execute(mark, (file, "done"))
        conn.execute(mark, (file, "proposed"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(mark, (file, "approved"))
        conn.execute("DELETE FROM files WHERE id = %s", (file,))  # forgetting a place keeps the marks' record
        assert conn.execute("SELECT count(*), count(file_id) FROM cleanup_marks").fetchone() == (2, 0)


def test_files_from_before_the_importance_level_have_none_and_a_level_stays_between_0_and_1(test_database):
    with catalogue_before("011") as url, connect(url) as conn:
        place = conn.execute("INSERT INTO places (name, kind, root) VALUES ('Team site', 'folder', '/t') "
                             "RETURNING id").fetchone()[0]
        conn.execute("INSERT INTO files (place_id, path, size_bytes) VALUES (%s, '/t/a.pdf', 1)", (place,))
        assert migrate(conn) == migrations_from("011")
        assert conn.execute("SELECT importance FROM files").fetchall() == [(None,)]
        conn.execute("UPDATE files SET importance = 0.25")
        assert conn.execute("SELECT importance FROM files").fetchall() == [(0.25,)]
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE files SET importance = 1.5")


def test_marks_from_before_changes_were_possible_have_not_been_changed(test_database):
    with catalogue_before("012") as url, connect(url) as conn:
        conn.execute("INSERT INTO cleanup_marks (path, place_name, size_bytes, action, why, reason, effects, "
                     "freed_bytes, freed_estimated, status, proposed_by) VALUES ('/t/a.pdf', 'Team site', 1, 'delete', "
                     "'empty', 'an empty file', 'nothing', 0, false, 'proposed', 'ffdrive')")
        assert migrate(conn) == migrations_from("012")
        assert conn.execute("SELECT changed_by, changed_at FROM cleanup_marks").fetchall() == [(None, None)]


def test_figures_have_a_table_of_their_own(test_database):
    with connect(test_database) as conn:
        columns = [r[0] for r in conn.execute("SELECT column_name FROM information_schema.columns "
                                              "WHERE table_name = 'figures' ORDER BY ordinal_position")]
    assert columns == ["id", "content_id", "page_number", "image_path", "width", "height", "bbox"]


def test_without_the_bin_a_binned_file_is_removed_a_restored_mark_cancelled_and_the_settings_table_stays(test_database):
    with catalogue_before("014") as url, connect(url) as conn:
        place = conn.execute("INSERT INTO places (name, kind, root) VALUES ('Team site', 'folder', '/t') "
                             "RETURNING id").fetchone()[0]
        conn.execute("INSERT INTO files (place_id, path, size_bytes, state, note) VALUES (%s, '/t/a.pdf', 1, 'binned', "
                     "'moved to the bin in clean-up')", (place,))
        mark = ("INSERT INTO cleanup_marks (path, place_name, size_bytes, action, level, why, reason, effects, "
                "freed_bytes, freed_estimated, status, proposed_by, outcome) VALUES (%s, 'Team site', 1, %s, %s, 'copy', "
                "'a copy', 'nothing', 1, false, %s, 'ffdrive', %s)")
        conn.execute(mark, ("/t/a.pdf", "delete", None, "restored", None))
        conn.execute(mark, ("/t/Kick off.mp4", "downgrade", "A", "done",
                            "replaced by Kick off.ffdrive; the recording is in the bin"))
        conn.execute("INSERT INTO settings (name, value) VALUES ('bin_days', '{\"copies\": 60, \"replaced\": 90}')")
        assert migrate(conn)[0] == "014_no_bin.sql"
        assert conn.execute("SELECT state, note FROM files").fetchall() == [("removed", "moved to the bin in clean-up")]
        assert conn.execute("SELECT status, outcome FROM cleanup_marks ORDER BY id").fetchall() == [
            ("cancelled", "put back from the bin"), ("done", "replaced by Kick off.ffdrive")]
        assert conn.execute(
            "SELECT to_regclass('cleanup_bin')::text, (SELECT count(*) FROM settings WHERE name = 'bin_days')"
        ).fetchone() == (None, 0)
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(mark, ("/t/b.pdf", "delete", None, "restored", None))


def test_importance_from_use_and_default_rules_are_added_by_015_and_016(test_database):
    with catalogue_before("015") as url, connect(url) as conn:
        place = conn.execute("INSERT INTO places (name, kind, root) VALUES ('Team site', 'folder', '/t') "
                             "RETURNING id").fetchone()[0]
        file_id = conn.execute("INSERT INTO files (place_id, path, size_bytes) VALUES (%s, '/t/a.mp4', 1) RETURNING id",
                               (place,)).fetchone()[0]
        applied = migrate(conn)
        assert applied[:2] == ["015_importance_from_use.sql", "016_rules.sql"]
        assert conn.execute("SELECT accessed_at FROM files WHERE id = %s", (file_id,)).fetchone() == (None,)
        for source in ("audit", "scan", "viewer"):
            conn.execute("INSERT INTO file_accesses (file_id, at, source) VALUES (%s, now(), %s) "
                         "ON CONFLICT DO NOTHING", (file_id, source))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO file_accesses (file_id, at, source) VALUES (%s, now(), 'unknown')", (file_id,))
        conn.execute("INSERT INTO cleanup_marks (file_id, path, place_name, size_bytes, action, level, why, reason, "
                     "effects, freed_bytes, freed_estimated, status, proposed_by) VALUES (%s, '/t/a.mp4', 'Team site', "
                     "1, 'downgrade', 'C', 'unimportant', 'low importance', 'smaller', 0, true, 'proposed', 'ffdrive')",
                     (file_id,))
        keys = [r[0] for r in conn.execute("SELECT name FROM settings ORDER BY name")]
        assert keys == ["important_rules", "large_bytes", "leave_alone_from", "skip_rules"]


def test_important_files_and_cleanup_suppressions_are_added_by_017(test_database):
    with catalogue_before("017") as url, connect(url) as conn:
        place = conn.execute("INSERT INTO places (name, kind, root) VALUES ('Team site', 'folder', '/t') "
                             "RETURNING id").fetchone()[0]
        file_id = conn.execute("INSERT INTO files (place_id, path, size_bytes) VALUES (%s, '/t/a.pdf', 1) RETURNING id",
                               (place,)).fetchone()[0]
        applied = migrate(conn)
        assert applied[0] == "017_important_files.sql"
        assert conn.execute("SELECT important, important_rule FROM files WHERE id = %s", (file_id,)).fetchone() == (
            False, None)
        conn.execute("INSERT INTO cleanup_suppressions (file_id, path, until_at, by_whom) "
                     "VALUES (%s, '/t/a.pdf', NULL, 'anna')", (file_id,))
        conn.execute("DELETE FROM files WHERE id = %s", (file_id,))
        assert conn.execute("SELECT count(*) FROM cleanup_suppressions").fetchone() == (0,)


def test_auto_scan_columns_and_checks_are_added_by_018(test_database):
    with catalogue_before("018") as url, connect(url) as conn:
        place = conn.execute("INSERT INTO places (name, kind, root) VALUES ('Team site', 'folder', '/t') "
                             "RETURNING id").fetchone()[0]
        applied = migrate(conn)
        assert applied[0] == "018_auto_scans.sql"
        assert conn.execute(
            "SELECT scan_every_hours, scan_when_full_percent, last_auto_scan FROM places WHERE id = %s", (place,)
        ).fetchone() == (None, None, None)
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE places SET scan_every_hours = 0 WHERE id = %s", (place,))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE places SET scan_when_full_percent = 100 WHERE id = %s", (place,))


def test_relations_tables_and_relations_due_column_are_added_by_019(test_database):
    with catalogue_before("019") as url, connect(url) as conn:
        place = conn.execute("INSERT INTO places (name, kind, root) VALUES ('Team site', 'folder', '/t') "
                             "RETURNING id").fetchone()[0]
        f1 = conn.execute("INSERT INTO files (place_id, path, size_bytes) VALUES (%s, '/t/a.pdf', 1) RETURNING id",
                          (place,)).fetchone()[0]
        f2 = conn.execute("INSERT INTO files (place_id, path, size_bytes) VALUES (%s, '/t/b.pdf', 1) RETURNING id",
                          (place,)).fetchone()[0]
        applied = migrate(conn)
        assert applied[0] == "019_relations.sql"
        assert conn.execute("SELECT relations_due FROM files WHERE id = %s", (f1,)).fetchone() == (True,)
        conn.execute("INSERT INTO relations (from_file, to_file, kind, strength, evidence, source, computed_at) "
                     "VALUES (%s, %s, 'same_topic', 0.8, 'both cover Aurora', 'test-v1', now())", (f1, f2))
        conn.execute("INSERT INTO relation_runs (source, started_at, finished_at, files_checked, added, updated, removed) "
                     "VALUES ('test-v1', now(), now(), 2, 1, 0, 0)")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO relations (from_file, to_file, kind, strength, evidence, source, computed_at) "
                         "VALUES (%s, %s, 'same_topic', 0.5, 'self', 'test-v1', now())", (f1, f1))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO relations (from_file, to_file, kind, strength, evidence, source, computed_at) "
                         "VALUES (%s, %s, 'same_topic', 0.0, 'zero', 'test-v1', now())", (f1, f2))
