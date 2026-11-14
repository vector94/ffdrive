"""The API's reply shapes are declared, so the React app's types can be generated from them, and long lists come
in pages."""

import json
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from conftest import place_with
from fakes import speaking
from signing_in import signed_in
from ffdrive.core import db as database
from ffdrive.core.catalogue import APP_PLACE, Catalogue
from ffdrive.processing.pdfs import add_pdf
from ffdrive.web.app import create_app

LOCAL = "http://127.0.0.1"
UI_ROUTES = ["/api/items", "/api/items/{item_id}", "/api/jobs", "/api/places", "/api/duplicates", "/api/savings",
             "/api/health", "/api/items/{item_id}/related", "/api/items/{item_id}/diff/{other_id}",
             "/api/questions/{trace_id}", "/api/settings/video", "/api/cleanup/notices", "/api/cleanup/leaver/targets",
             "/api/cleanup/important", "/api/settings", "/api/export/summary"]
SCHEMA = Path(__file__).parents[2] / "ui" / "openapi.json"


@pytest.fixture
def client(db, tmp_path):
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out", engines=speaking())
    with TestClient(app, base_url=LOCAL) as c:
        yield signed_in(c)


def another_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Another deck about something else entirely", fontsize=20)
    doc.save(path)
    doc.close()
    return path


@pytest.fixture
def two_processed_items(db, samples, tmp_path):
    cat = Catalogue.open(db)
    try:
        add_pdf(cat, samples.pdf)
        add_pdf(cat, another_pdf(tmp_path / "Other.pdf"))
    finally:
        cat.close()


@pytest.fixture
def uploaded_item(db, samples):
    cat = Catalogue.open(db)
    try:
        add_pdf(cat, samples.pdf)  # added in the app, as an upload or a pasted path is
    finally:
        cat.close()


def test_the_ui_routes_declare_their_shapes(client):
    paths = client.get("/openapi.json").json()["paths"]
    for route in UI_ROUTES:
        assert "$ref" in json.dumps(paths[route]["get"]["responses"]["200"]), route


def test_the_committed_schema_matches_the_app(client):
    assert SCHEMA.exists(), "write it with: uv run python -m ffdrive.web.openapi > ui/openapi.json"
    assert json.loads(SCHEMA.read_text()) == client.get("/openapi.json").json(), (
        "the API changed: run uv run python -m ffdrive.web.openapi > ui/openapi.json, then npm --prefix ui run types")


def test_lists_come_in_pages_with_their_total(client, two_processed_items):
    first = client.get("/api/items?limit=1")
    assert len(first.json()) == 1 and first.headers["X-Total-Count"] == "2"
    assert client.get("/api/items?limit=1&offset=1").json()[0]["id"] != first.json()[0]["id"]
    assert len(client.get("/api/items").json()) == 2  # no limit: the whole list, as before


def test_the_library_list_is_filtered_and_sorted_before_it_is_paged(client, two_processed_items):
    names = lambda reply: [item["name"] for item in reply.json()]  # noqa: E731
    reply = client.get("/api/items?q=road&limit=1")
    assert names(reply) == ["Roadmap.pdf"] and reply.headers["X-Total-Count"] == "1"
    assert names(client.get("/api/items?sort=name")) == ["Other.pdf", "Roadmap.pdf"]
    assert names(client.get("/api/items?sort=name&order=desc")) == ["Roadmap.pdf", "Other.pdf"]
    assert names(client.get("/api/items?kind=recording")) == []
    assert client.get("/api/items?sort=sideways").status_code == 422
    assert client.get("/api/items?sort=name&order=up").status_code == 422
    assert client.get("/api/items?kind=video").status_code == 422


def test_duplicates_come_in_pages_with_their_total(client, samples, tmp_path):
    other = another_pdf(tmp_path / "Other.pdf")
    team = place_with(tmp_path / "team", samples.pdf, other)
    home = place_with(tmp_path / "home", samples.pdf_copy, other)
    for folder, name in [(team, "Team site"), (home, "Home drive")]:
        assert client.post("/api/scan", json={"path": str(folder), "name": name}).status_code == 200
    first = client.get("/api/duplicates?limit=1")
    assert len(first.json()) == 1 and first.headers["X-Total-Count"] == "2"
    assert client.get("/api/duplicates?limit=1&offset=1").json()[0]["sha256"] != first.json()[0]["sha256"]
    assert len(client.get("/api/duplicates").json()) == 2


def test_a_quick_upload_names_the_apps_place(client, uploaded_item):
    assert client.get("/api/items").json()[0]["places"] == [APP_PLACE]


def test_health_is_ok_when_the_database_answers(client):
    assert client.get("/api/health").json()["postgres"] == "ok"


def test_health_says_how_to_start_the_database_when_it_is_down(client, monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("connection refused")
    monkeypatch.setattr(database, "connect", refuse)
    reply = client.get("/api/health")
    assert reply.status_code == 200 and reply.json()["postgres"] == "down"
    assert "docker compose up -d postgres" in reply.json()["message"]  # the same plain message as everywhere else


def test_a_document_carries_its_library_row(client, uploaded_item):
    row = client.get("/api/items").json()[0]
    assert client.get(f"/api/items/{row['id']}").json()["item"] == row  # the viewer's header: where from, sizes


@pytest.fixture
def level_b_item(db, samples, tmp_path):
    from ffdrive.processing.recordings import process_recording
    from ffdrive.core.probe import sha256_of

    cat = Catalogue.open(db)
    try:
        process_recording(samples.video, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out",
                          engines=speaking(), level="B")
        return cat.find_source_by_sha256(sha256_of(samples.video))
    finally:
        cat.close()


def test_audio_endpoint_supports_byte_ranges(client, level_b_item):
    reply = client.get(f"/api/items/{level_b_item}/audio", headers={"Range": "bytes=0-63"})
    assert reply.status_code == 206 and len(reply.content) == 64 and reply.headers["content-type"] == "audio/ogg"
