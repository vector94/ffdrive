"""Who may open a content's pieces (the content_access view), the search tables, and search health."""
import os
from importlib import resources

import pytest
from fastapi.testclient import TestClient

from conftest import place_with
from decks import make_deck
from fakes import speaking
from signing_in import signed_in
from ffdrive.processing.pdfs import add_pdf
from ffdrive.storage.scan import scan_place
from ffdrive.web.app import create_app

LOCAL = "http://127.0.0.1"


def access(cat, content_id):
    return cat.connection.execute("SELECT allowed_principals FROM content_access WHERE content_id = %s",
                                  (content_id,)).fetchone()[0]


def set_acl(cat, place, principals):
    cat.connection.execute("UPDATE places SET acl_principals = %s WHERE name = %s", (principals, place))


def remember(cat, content_id, *places):
    """What the outbox does when a content's active storage copies change (Task 2): remember their places."""
    cat.connection.execute("UPDATE contents SET last_place_ids = ARRAY(SELECT id FROM places WHERE name = ANY(%s)) "
                           "WHERE id = %s", (list(places), content_id))


def forget_memory(cat, content_id):
    cat.connection.execute("UPDATE contents SET last_place_ids = NULL, last_principals = NULL WHERE id = %s",
                           (content_id,))


def added_in_app(cat, pdf):
    return cat.get_slide(add_pdf(cat, pdf)[0]).origin_source_id


def delete_and_rescan(cat, folder, name):
    for pdf in folder.glob("*.pdf"):
        pdf.unlink()
    scan_place(cat, folder, name=name)


def test_a_processed_file_is_open_only_to_whom_its_storage_copy_allows(cat, tmp_path):
    pdf = make_deck(tmp_path / "Pay scales.pdf", ["Pay scales 2026"])
    scan_place(cat, place_with(tmp_path / "hr", pdf), name="hr")
    set_acl(cat, "hr", ["hr"])
    content = added_in_app(cat, pdf)  # its copy in the app's own place is open to everyone
    assert access(cat, content) == ["hr"]


def test_access_unions_the_active_copies_and_skips_removed_ones(cat, tmp_path):
    pdf = make_deck(tmp_path / "Roadmap.pdf", ["Roadmap 2026"])
    for place in ("open", "hr", "finance"):
        scan_place(cat, place_with(tmp_path / place, pdf), name=place)
    set_acl(cat, "hr", ["hr"])
    set_acl(cat, "finance", ["finance"])
    delete_and_rescan(cat, tmp_path / "finance", "finance")
    content = added_in_app(cat, pdf)
    assert access(cat, content) == ["*", "hr"]


def test_a_place_locked_to_nobody_gives_nobody(cat, tmp_path):
    pdf = make_deck(tmp_path / "Board.pdf", ["Board minutes"])
    scan_place(cat, place_with(tmp_path / "board", pdf), name="board")
    set_acl(cat, "board", [])
    content = added_in_app(cat, pdf)
    cat.connection.execute("UPDATE contents SET last_principals = '{*}' WHERE id = %s", (content,))
    assert access(cat, content) == []


def test_a_deleted_original_follows_the_places_it_was_last_in(cat, tmp_path):
    pdf = make_deck(tmp_path / "Pay scales.pdf", ["Pay scales 2026"])
    content = added_in_app(cat, pdf)
    scan_place(cat, place_with(tmp_path / "hr", pdf), name="hr")
    set_acl(cat, "hr", ["hr"])
    remember(cat, content, "hr")
    delete_and_rescan(cat, tmp_path / "hr", "hr")
    assert access(cat, content) == ["hr"]
    set_acl(cat, "hr", ["hr-leads"])  # tightened after the original was deleted
    assert access(cat, content) == ["hr-leads"]


def test_a_copy_removed_earlier_never_widens_access(cat, tmp_path):
    pdf = make_deck(tmp_path / "Salaries.pdf", ["Salaries 2026"])
    content = added_in_app(cat, pdf)
    scan_place(cat, place_with(tmp_path / "open", pdf), name="open")
    scan_place(cat, place_with(tmp_path / "hr", pdf), name="hr")
    set_acl(cat, "hr", ["hr"])
    delete_and_rescan(cat, tmp_path / "open", "open")  # moved into HR
    remember(cat, content, "hr")
    delete_and_rescan(cat, tmp_path / "hr", "hr")  # then deleted
    assert access(cat, content) == ["hr"]


def test_once_those_places_are_gone_access_is_the_last_kept(cat, tmp_path):
    content = added_in_app(cat, make_deck(tmp_path / "Pay scales.pdf", ["Pay scales 2026"]))
    cat.connection.execute("UPDATE contents SET last_place_ids = '{999999}', last_principals = '{hr}' WHERE id = %s",
                           (content,))
    assert access(cat, content) == ["hr"]


def test_seen_in_storage_with_nothing_kept_gives_nobody(cat, tmp_path):
    pdf = make_deck(tmp_path / "Budget.pdf", ["Budget 2026"])
    scan_place(cat, place_with(tmp_path / "finance", pdf), name="finance")
    content = added_in_app(cat, pdf)
    delete_and_rescan(cat, tmp_path / "finance", "finance")
    forget_memory(cat, content)
    assert access(cat, content) == []


def test_a_file_only_added_in_the_app_is_open_as_the_app_place_allows(cat, tmp_path):
    content = added_in_app(cat, make_deck(tmp_path / "Notes.pdf", ["Team notes"]))
    assert access(cat, content) == ["*"]


def test_the_migration_remembers_where_contents_are(cat, tmp_path):
    pdf = make_deck(tmp_path / "Roadmap.pdf", ["Roadmap 2026"])
    scan_place(cat, place_with(tmp_path / "hr", pdf), name="hr")
    content = added_in_app(cat, pdf)
    forget_memory(cat, content)
    migration = resources.files("ffdrive.core").joinpath("migrations", "006_pieces_outbox_and_question_log.sql")
    backfill = next(s for s in migration.read_text(encoding="utf-8").split(";") if "SET last_place_ids" in s)
    cat.connection.execute(backfill)
    hr = cat.connection.execute("SELECT id FROM places WHERE name = 'hr'").fetchone()[0]
    assert cat.connection.execute("SELECT last_place_ids FROM contents WHERE id = %s", (content,)).fetchone()[0] == [hr]


def test_the_own_data_count_includes_the_new_tables(cat):
    before = cat.own_table_bytes()
    cat.connection.execute(
        "INSERT INTO question_log (trace_id, actor, principals, query, mode, status, answer, duration_ms) "
        "VALUES ('t1', 'user', '{*}', 'q', 'ask', 'answered', %s, 1)", (os.urandom(200_000).hex(),))
    assert cat.own_table_bytes() - before >= 300_000


@pytest.fixture
def client(db, tmp_path):
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out", engines=speaking())
    with TestClient(app, base_url=LOCAL) as c:
        yield signed_in(c)


def test_health_says_how_to_start_search_when_it_is_down(client, monkeypatch):
    monkeypatch.setenv("FFDRIVE_OPENSEARCH_URL", "http://127.0.0.1:9")  # nothing listens there
    health = client.get("/api/health").json()
    assert health["search"] == "down"
    assert "docker compose up -d --wait opensearch" in health["search_message"]


def test_health_counts_the_rows_waiting_for_the_index(client, cat):
    cat.connection.execute("INSERT INTO outbox (op, piece_id) VALUES ('upsert_piece', 1), ('upsert_piece', 2), "
                           "('delete_piece', 3)")
    cat.connection.execute("INSERT INTO outbox (op, piece_id, processed_at) VALUES ('upsert_piece', 4, now())")
    assert client.get("/api/health").json()["index_waiting"] == 3
