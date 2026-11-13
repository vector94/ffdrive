import os
from contextlib import contextmanager
from importlib import resources

import psycopg
import pytest
from psycopg.sql import SQL, Identifier

from ffdrive.core.db import connect, database_url, migrate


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
            for file in sorted(resources.files("ffdrive.core").joinpath("migrations").iterdir(), key=lambda f: f.name):
                if file.name < version:
                    conn.execute(file.read_text(encoding="utf-8"))
                    conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (file.name,))
        yield f"{base}/{name}"
    finally:
        admin.execute(SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(Identifier(name)))
        admin.close()


def test_documents_and_pictures_become_kinds_and_a_deck_stays_a_deck(test_database):
    with catalogue_before("007") as url, connect(url) as conn:
        conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, 'pptx', 9)", ("a" * 64,))
        assert migrate(conn) == [
            "007_documents.sql", "008_content_fingerprint.sql", "009_cleanup.sql", "010_media_info.sql",
            "011_importance.sql", "012_changed_marks.sql", "013_bin.sql", "014_accounts.sql",
            "014_leaver_and_governance.sql", "015_subclips_and_near_duplicates.sql", "016_ask_again.sql",
            "017_file_openings.sql", "018_automatic_scans.sql", "019_file_relations.sql",
        ]
        assert conn.execute("SELECT kind FROM contents").fetchall() == [("pptx",)]
        for n, kind in enumerate(("pdf", "pptx", "document", "image", "recording", "other")):
            conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, %s, 1)", (str(n) * 64, kind))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, 'spreadsheet', 9)", ("b" * 64,))


def test_contents_from_before_the_fingerprint_have_none_until_the_next_scan(test_database):
    with catalogue_before("008") as url, connect(url) as conn:
        conn.execute("INSERT INTO contents (sha256, kind, size_bytes) VALUES (%s, 'pdf', 9)", ("a" * 64,))
        assert migrate(conn) == ["008_content_fingerprint.sql", "009_cleanup.sql", "010_media_info.sql",
                                 "011_importance.sql", "012_changed_marks.sql", "013_bin.sql", "014_accounts.sql",
                                 "014_leaver_and_governance.sql", "015_subclips_and_near_duplicates.sql",
                                 "016_ask_again.sql", "017_file_openings.sql", "018_automatic_scans.sql",
                                 "019_file_relations.sql"]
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
        assert migrate(conn) == ["011_importance.sql", "012_changed_marks.sql", "013_bin.sql", "014_accounts.sql",
                                 "014_leaver_and_governance.sql", "015_subclips_and_near_duplicates.sql",
                                 "016_ask_again.sql", "017_file_openings.sql", "018_automatic_scans.sql",
                                 "019_file_relations.sql"]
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
        assert migrate(conn) == [
            "012_changed_marks.sql", "013_bin.sql", "014_accounts.sql", "014_leaver_and_governance.sql",
            "015_subclips_and_near_duplicates.sql", "016_ask_again.sql", "017_file_openings.sql",
            "018_automatic_scans.sql", "019_file_relations.sql",
        ]
        assert conn.execute("SELECT changed_by, changed_at FROM cleanup_marks").fetchall() == [(None, None)]


def test_figures_have_a_table_of_their_own(test_database):
    with connect(test_database) as conn:
        columns = [r[0] for r in conn.execute("SELECT column_name FROM information_schema.columns "
                                              "WHERE table_name = 'figures' ORDER BY ordinal_position")]
    assert columns == ["id", "content_id", "page_number", "image_path", "width", "height", "bbox"]


def test_a_mark_can_be_restored_and_the_bin_and_the_settings_have_tables_of_their_own(test_database):
    with catalogue_before("013") as url, connect(url) as conn:
        restored = ("INSERT INTO cleanup_marks (path, place_name, size_bytes, action, why, reason, effects, "
                    "freed_bytes, freed_estimated, status, proposed_by) VALUES ('/t/a.pdf', 'Team site', 1, 'delete', "
                    "'copy', 'a copy', 'nothing', 1, false, 'restored', 'ffdrive')")
        with pytest.raises(psycopg.errors.CheckViolation):  # each statement commits on its own
            conn.execute(restored)
        assert migrate(conn) == [
            "013_bin.sql", "014_accounts.sql", "014_leaver_and_governance.sql", "015_subclips_and_near_duplicates.sql",
            "016_ask_again.sql", "017_file_openings.sql", "018_automatic_scans.sql", "019_file_relations.sql",
        ]
        conn.execute(restored)
        assert [conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in ("cleanup_bin", "settings")] == [
            0, 0]


def test_an_account_is_an_admin_or_a_user_with_a_name_of_its_own_and_its_sessions_go_with_it(test_database):
    with catalogue_before("014") as url, connect(url) as conn:
        assert migrate(conn) == [
            "014_accounts.sql", "014_leaver_and_governance.sql", "015_subclips_and_near_duplicates.sql",
            "016_ask_again.sql", "017_file_openings.sql", "018_automatic_scans.sql", "019_file_relations.sql",
        ]
        add = "INSERT INTO users (name, password_hash, role) VALUES (%s, 'scrypt$16384$8$1$00$00', %s) RETURNING id"
        ada = conn.execute(add, ("Ada", "admin")).fetchone()[0]
        conn.execute(add, ("Grace", "user"))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(add, ("Linus", "owner"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(add, ("Ada", "user"))
        conn.execute("INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (%s, %s, now())", ("a" * 64, ada))
        assert conn.execute("SELECT created_at <= now() FROM users WHERE id = %s", (ada,)).fetchone()[0]
        conn.execute("DELETE FROM users WHERE id = %s", (ada,))
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0


def test_leaver_why_and_important_note_migrate_cleanly(test_database):
    with catalogue_before("014") as url, connect(url) as conn:
        leaver = ("INSERT INTO cleanup_marks (path, place_name, size_bytes, action, why, reason, effects, "
                  "freed_bytes, freed_estimated, status, proposed_by) VALUES ('/t/a.pdf', 'Personal', 1, 'delete', "
                  "'leaver', 'copy elsewhere', 'nothing', 1, false, 'proposed', 'ffdrive')")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(leaver)
        assert migrate(conn) == [
            "014_accounts.sql", "014_leaver_and_governance.sql", "015_subclips_and_near_duplicates.sql",
            "016_ask_again.sql", "017_file_openings.sql", "018_automatic_scans.sql", "019_file_relations.sql",
        ]
        conn.execute(leaver)
        place = conn.execute("INSERT INTO places (name, kind, root) VALUES ('Team', 'shared_site', '/t') RETURNING id").fetchone()[0]
        conn.execute("INSERT INTO files (place_id, path, size_bytes, important, important_note) "
                     "VALUES (%s, '/t/c.pdf', 1, TRUE, 'Signed contract')", (place,))
        assert conn.execute("SELECT important, important_note FROM files").fetchall() == [(True, "Signed contract")]


def test_subclips_tables_and_why_migrate_cleanly(test_database):
    with catalogue_before("015") as url, connect(url) as conn:
        subclip = ("INSERT INTO cleanup_marks (path, place_name, size_bytes, action, why, reason, effects, "
                   "freed_bytes, freed_estimated, status, proposed_by) VALUES ('/t/clip.mp4', 'Personal', 10, "
                   "'delete', 'subclip', 'contained in full recording', 'nothing', 10, false, 'proposed', 'ffdrive')")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(subclip)
        assert migrate(conn) == [
            "015_subclips_and_near_duplicates.sql", "016_ask_again.sql", "017_file_openings.sql",
            "018_automatic_scans.sql", "019_file_relations.sql",
        ]
        conn.execute(subclip)
        assert conn.execute(
            "SELECT keep_offset_s, keep_end_s FROM cleanup_marks WHERE why = 'subclip'"
        ).fetchall() == [(None, None)]
        assert [conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                for t in ("recording_signatures", "recording_subclips")] == [0, 0]


def test_a_declined_mark_can_ask_again_later_and_older_declines_stay_for_good(test_database):
    with catalogue_before("016") as url, connect(url) as conn:
        conn.execute(
            "INSERT INTO cleanup_marks (path, place_name, size_bytes, action, why, reason, effects, "
            "freed_bytes, freed_estimated, status, proposed_by) VALUES ('/t/clip.mp4', 'Personal', 10, "
            "'delete', 'subclip', 'contained in full recording', 'nothing', 10, false, 'declined', 'ffdrive')"
        )
        assert migrate(conn) == [
            "016_ask_again.sql", "017_file_openings.sql", "018_automatic_scans.sql", "019_file_relations.sql"
        ]
        assert conn.execute("SELECT ask_again_at FROM cleanup_marks").fetchall() == [(None,)]


def test_files_can_be_counted_as_opened(test_database):
    with catalogue_before("017") as url, connect(url) as conn:
        assert migrate(conn) == ["017_file_openings.sql", "018_automatic_scans.sql", "019_file_relations.sql"]
        assert conn.execute("SELECT count(*) FROM file_openings").fetchone()[0] == 0


def test_places_can_be_scanned_by_themselves(test_database):
    with catalogue_before("018") as url, connect(url) as conn:
        conn.execute("INSERT INTO places (name, kind, root) VALUES ('Team site', 'folder', '/t')")
        assert migrate(conn) == ["018_automatic_scans.sql", "019_file_relations.sql"]
        assert conn.execute(
            "SELECT scan_every_hours, size_limit_bytes, scan_when_full_percent, measured_bytes, measured_at, "
            "last_auto_scan FROM places"
        ).fetchall() == [(None, None, None, None, None, None)]


def test_files_can_be_related(test_database):
    with catalogue_before("019") as url, connect(url) as conn:
        place = conn.execute("INSERT INTO places (name, kind, root) VALUES ('Team site', 'folder', '/t') RETURNING id").fetchone()[0]
        first = conn.execute("INSERT INTO files (place_id, path, size_bytes) VALUES (%s, '/t/a.mp4', 10) RETURNING id", (place,)).fetchone()[0]
        second = conn.execute("INSERT INTO files (place_id, path, size_bytes) VALUES (%s, '/t/b.mp4', 20) RETURNING id", (place,)).fetchone()[0]
        assert migrate(conn) == ["019_file_relations.sql"]
        conn.execute(
            "INSERT INTO relations (from_file, to_file, kind, strength, evidence, computed_at) "
            "VALUES (%s, %s, 'part_of', 0.96, 'part of b.mp4, 00:10 to 01:00', now())",
            (first, second),
        )
        assert conn.execute("SELECT kind, source FROM relations").fetchall() == [("part_of", "ffdrive")]
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO relations (from_file, to_file, kind, strength, evidence, computed_at) "
                "VALUES (%s, %s, 'same_topic', 0.5, 'nope', now())",
                (first, second),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO relations (from_file, to_file, kind, strength, evidence, computed_at) "
                "VALUES (%s, %s, 'same_content', 1.0, 'self', now())",
                (first, first),
            )
        conn.execute("DELETE FROM files WHERE id = %s", (first,))
        assert conn.execute("SELECT count(*) FROM relations").fetchone()[0] == 0
