import time
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from conftest import place_with
from slimstore.web.app import create_app

LOCAL = "http://127.0.0.1"


@pytest.fixture
def folders(samples, tmp_path):
    """Team site 里的 Roadmap.pdf，个人盘里它的副本和一个空文件。"""
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    (home / "empty.txt").touch()
    return team, home


def app(tmp_path, every_s: float = 3600.0) -> TestClient:
    return TestClient(create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out",
                                 transcriber=lambda *a: [], cleanup_every_s=every_s), base_url=LOCAL)


def scanned(client, folders):
    team, home = folders
    client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"})
    client.post("/api/scan", json={"path": str(home), "name": "Personal drive", "kind": "personal_drive"})


def test_proposals_come_with_why_their_effects_and_the_space_they_free(db, folders, samples, tmp_path):
    with app(tmp_path) as client:
        scanned(client, folders)
        assert client.post("/api/cleanup/propose").json() == {"added": 2, "updated": 0, "withdrawn": 0}
        marks = {m["path"].rsplit("/", 1)[1]: m for m in client.get("/api/cleanup/marks?status=proposed").json()}
        copy = marks["Roadmap (1).pdf"]
        assert {k: copy[k] for k in ("action", "what", "why", "reason", "freed_bytes", "freed_estimated", "status",
                                     "proposed_by")} == {
            "action": "delete", "what": "delete", "why": "copy", "reason": "an exact copy of Roadmap.pdf in Team site",
            "freed_bytes": samples.pdf.stat().st_size, "freed_estimated": False, "status": "proposed",
            "proposed_by": "slimstore"}
        assert copy["keep_path"] == str((folders[0] / "Roadmap.pdf").resolve())
        assert marks["empty.txt"]["reason"] == "an empty file"


def test_approving_everything_the_page_selected_then_carrying_out_what_is_due(db, folders, tmp_path):
    with app(tmp_path) as client:
        scanned(client, folders)
        client.post("/api/cleanup/propose")
        ids = [m["id"] for m in client.get("/api/cleanup/marks?status=proposed").json()]
        approved = client.post("/api/cleanup/approve", json={"ids": ids}).json()
        due = {datetime.fromisoformat(m["due_at"]).date() for m in approved}
        assert due == {(datetime.now(UTC) + timedelta(days=7)).date()} and {m["status"] for m in approved} == {"approved"}
        assert client.post("/api/cleanup/run").json() == []  # not due yet
        client.post("/api/cleanup/cancel", json={"ids": ids})
        client.post("/api/cleanup/propose")
        ids = [m["id"] for m in client.get("/api/cleanup/marks?status=proposed").json()]
        client.post("/api/cleanup/approve", json={"ids": ids, "due_on": "2000-01-01"})
        done = client.post("/api/cleanup/run").json()
        assert sorted(m["status"] for m in done) == ["done", "done"]
        assert not (folders[1] / "Roadmap (1).pdf").exists() and (folders[0] / "Roadmap.pdf").exists()
        events = [e["event"] for e in client.get(f"/api/cleanup/marks/{done[0]['id']}/history").json()]
        assert events == ["proposed", "approved", "started", "done"]


def test_a_mark_that_is_not_proposed_cannot_be_approved_and_an_unknown_one_is_not_found(db, folders, tmp_path):
    with app(tmp_path) as client:
        scanned(client, folders)
        client.post("/api/cleanup/propose")
        [first, second] = [m["id"] for m in client.get("/api/cleanup/marks").json()]
        client.post("/api/cleanup/decline", json={"ids": [first]})
        refused = client.post("/api/cleanup/approve", json={"ids": [second, first]})
        assert (refused.status_code, refused.json()["detail"]) == (
            409, f"mark {first} is declined; only a proposed mark can be approved")
        assert client.get("/api/cleanup/marks?status=proposed").json()[0]["id"] == second  # nothing was approved
        assert client.post("/api/cleanup/approve", json={"ids": [9999]}).status_code == 404


def test_the_admins_own_mark_is_checked_before_it_is_made(db, folders, tmp_path):
    team, home = folders
    with app(tmp_path) as client:
        scanned(client, folders)
        client.post("/api/cleanup/propose")
        refusals = [client.post("/api/cleanup/marks", json=body) for body in (
            {"path": str(team / "Roadmap.pdf"), "action": "downgrade", "level": "A"},
            {"path": str(team / "Roadmap.pdf"), "action": "delete"},
            {"path": str(team / "nowhere.pdf"), "action": "delete"})]
        assert [(r.status_code, r.json()["detail"]) for r in refusals] == [
            (409, "level A is for recordings"), (409, "every other copy is already marked for deletion"),
            (409, f"{(team / 'nowhere.pdf').resolve()} is not a file found in a scanned place")]
        made = client.post("/api/cleanup/marks", json={"path": str(home / "empty.txt"), "action": "delete"})
        assert made.status_code == 409 and made.json()["detail"].startswith("it already has a mark")


def test_the_app_carries_out_what_is_due_by_itself(db, folders, tmp_path):
    with app(tmp_path, every_s=0.2) as client:
        scanned(client, folders)
        client.post("/api/cleanup/propose")
        ids = [m["id"] for m in client.get("/api/cleanup/marks").json()]
        client.post("/api/cleanup/approve", json={"ids": ids, "due_on": str(date(2000, 1, 1))})
        end = time.monotonic() + 10
        while time.monotonic() < end and (folders[1] / "Roadmap (1).pdf").exists():
            time.sleep(0.1)
        assert not (folders[1] / "Roadmap (1).pdf").exists()
        assert {m["status"] for m in client.get("/api/cleanup/marks").json()} == {"done"}


def test_cleanup_stats_endpoint_tracks_proposed_approved_and_done_marks(db, folders, samples, tmp_path):
    pdf_bytes = samples.pdf.stat().st_size
    with app(tmp_path) as client:
        assert client.get("/api/cleanup/stats").json()["scanned_files"] == 0
        scanned(client, folders)
        client.post("/api/cleanup/propose")
        stats = client.get("/api/cleanup/stats").json()
        assert (stats["scanned_files"], stats["before_bytes"], stats["files"], stats["freed_bytes"],
                stats["after_bytes"]) == (3, pdf_bytes * 2, 2, pdf_bytes, pdf_bytes)
        assert stats["proposed"] == {"files": 2, "freed_bytes": pdf_bytes, "freed_estimated": False}
        assert stats["approved"] == {"files": 0, "freed_bytes": 0, "freed_estimated": False}
        assert stats["done"] == {"files": 0, "freed_bytes": 0, "freed_estimated": False}

        ids = [m["id"] for m in client.get("/api/cleanup/marks?status=proposed").json()]
        client.post("/api/cleanup/approve", json={"ids": ids, "due_on": "2000-01-01"})
        approved_stats = client.get("/api/cleanup/stats").json()
        assert (approved_stats["files"], approved_stats["approved"]["files"]) == (2, 2)

        client.post("/api/cleanup/run")
        done_stats = client.get("/api/cleanup/stats").json()
        assert (done_stats["scanned_files"], done_stats["before_bytes"], done_stats["files"],
                done_stats["freed_bytes"]) == (1, pdf_bytes, 0, 0)
        assert done_stats["done"] == {"files": 2, "freed_bytes": pdf_bytes, "freed_estimated": False}
