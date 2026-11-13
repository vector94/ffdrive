import io
import time
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from conftest import place_with
from ffdrive.db.inventory import Inventory
from ffdrive.db.rules import load_rules
from ffdrive.engines import Engines
from ffdrive.storage.rules import save_rules
from ffdrive.storage.scan import scan_place
from ffdrive.storage.upload import Upload, UploadRefused, browse_path, inspect_path, upload_to_place
from ffdrive.web.app import create_app

NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
LOCAL = "http://127.0.0.1"


def test_upload_to_place_creates_subfolders_avoids_overwriting_marks_important_and_honours_skip_rules(
        cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    save_rules(cat, replace(load_rules(cat), skip_rules=("*.tmp",)), "anna", NOW)

    first = upload_to_place(cat, "Team site", "", [
        Upload("Roadmap.pdf", io.BytesIO(samples.pdf.read_bytes()), important=True),
        Upload("Docs/2026/Note.md", io.BytesIO(b"# Note\n"), important=False),
        Upload("scratch.tmp", io.BytesIO(b"temp"), important=False),
    ])
    assert [path.relative_to(team.resolve()).as_posix() for path in first.saved] == [
        "Roadmap (2).pdf", "Docs/2026/Note.md"]
    assert [(path.name, rule) for path, rule in first.skipped] == [("scratch.tmp", "*.tmp")]

    by_name = {row.path.name: row for row in Inventory(cat).files()}
    assert by_name["Roadmap (2).pdf"].important is True
    assert by_name["Note.md"].important is False

    with pytest.raises(UploadRefused, match="cannot point outside the place"):
        upload_to_place(cat, "Team site", "../outside", [Upload("a.txt", io.BytesIO(b"x"))])


def test_browse_path_and_inspect_path_list_visible_entries_and_detect_folders_and_files(samples, tmp_path):
    (tmp_path / "Projects").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "Roadmap.pdf").write_bytes(samples.pdf.read_bytes())
    (tmp_path / "archive.zip").write_bytes(b"PK")

    listing = browse_path(str(tmp_path))
    assert [(entry.name, entry.kind) for entry in listing.entries] == [
        ("Projects", "folder"), ("archive.zip", "file"), ("Roadmap.pdf", "file")]
    assert listing.selected_file is None

    picked_file = browse_path(str(tmp_path / "Roadmap.pdf"))
    assert picked_file.path == tmp_path.resolve()
    assert picked_file.selected_file == (tmp_path / "Roadmap.pdf").resolve()

    assert inspect_path(str(tmp_path / "Projects")).kind == "folder"
    assert (inspect_path(str(tmp_path / "Roadmap.pdf")).kind,
            inspect_path(str(tmp_path / "Roadmap.pdf")).processable) == ("file", True)
    assert (inspect_path(str(tmp_path / "archive.zip")).kind,
            inspect_path(str(tmp_path / "archive.zip")).processable) == ("file", False)
    assert inspect_path(str(tmp_path / "missing")).exists is False


def test_upload_and_filesystem_endpoints_save_into_a_scanned_place_and_queue_processing(db, samples, tmp_path):
    team = place_with(tmp_path / "team")
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out",
                     engines=Engines(embeddings=None, search_index=None, answers=None))
    with TestClient(app, base_url=LOCAL) as client:
        client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"})
        browsed = client.get("/api/fs/browse", params={"path": str(tmp_path)}).json()
        assert any(entry["name"] == "team" and entry["kind"] == "folder" for entry in browsed["entries"])
        inspected = client.get("/api/fs/inspect", params={"path": str(team)}).json()
        assert (inspected["exists"], inspected["kind"]) == (True, "folder")

        reply = client.post(
            "/api/upload",
            data={"place": "Team site", "folder": "Specs/Q4", "paths": ["Roadmap.pdf"], "important": ["0"],
                  "modified": ["1767225600000"], "level": "A"},
            files=[("files", ("Roadmap.pdf", samples.pdf.read_bytes(), "application/pdf"))],
        )
        assert reply.status_code == 200
        body = reply.json()
        assert body["place"] == "Team site" and body["queued"] == ["Roadmap.pdf"]
        assert (team / "Specs" / "Q4" / "Roadmap.pdf").is_file()

        deadline = time.monotonic() + 30
        while client.get("/api/jobs").json()[0]["status"] not in ("done", "failed") and time.monotonic() < deadline:
            time.sleep(0.1)
        assert client.get("/api/jobs").json()[0]["status"] == "done"
