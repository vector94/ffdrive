import os
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from conftest import place_with
from ffdrive.cli import main
from ffdrive.db.connection import connect
from ffdrive.db.inventory import Inventory
from ffdrive.engines import Engines
from ffdrive.storage.importance import (AuditRefused, import_audit_log, importance_of, recent_accesses,
                                        update_importance)
from ffdrive.storage.scan import scan_place
from ffdrive.web.app import create_app

NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
LONG_AGO = NOW - timedelta(days=400)
LOCAL = "http://127.0.0.1"


def local_engines() -> Engines:
    return Engines(embeddings=None, search_index=None, answers=None)


def test_a_recent_change_or_recent_use_keeps_a_file_important():
    two_years = NOW - timedelta(days=730)
    assert importance_of(NOW - timedelta(days=1), 0, NOW) == pytest.approx(0.996, abs=1e-3)
    assert importance_of(two_years, 6, NOW) == pytest.approx(0.76, abs=1e-2)
    assert importance_of(two_years, 1, NOW) == pytest.approx(0.25, abs=1e-2)
    assert importance_of(NOW - timedelta(days=180), 0, NOW) == pytest.approx(0.5)
    assert importance_of(NOW + timedelta(days=2), 0, NOW) == 1.0
    assert importance_of(None, 5, NOW) is None


def old_note(tmp_path):
    team = place_with(tmp_path / "team", notes="minutes")
    note = team / "notes.txt"
    os.utime(note, (LONG_AGO.timestamp(), LONG_AGO.timestamp()))
    return team, note.resolve()


def test_a_scan_that_sees_a_newer_access_time_counts_one_opening_and_its_own_reading_never_does(cat, db, tmp_path):
    team, note = old_note(tmp_path)
    scan_place(cat, team, name="Team site")
    scan_place(cat, team, name="Team site")
    opened = NOW - timedelta(days=1)
    os.utime(note, (opened.timestamp(), LONG_AGO.timestamp()))
    scan_place(cat, team, name="Team site")
    scan_place(cat, team, name="Team site")
    with connect(db) as conn:
        assert conn.execute("SELECT source, at FROM file_accesses").fetchall() == [("scan", opened)]


def test_an_audit_log_counts_each_line_once_and_importance_counts_only_its_last_three_weeks(cat, tmp_path):
    team, note = old_note(tmp_path)
    scan_place(cat, team, name="Team site")
    days = (1, 2, 20, 22, 40)
    log = ["path,time,user", *(f"{note},{(NOW - timedelta(days=d)).isoformat()},anna" for d in days),
           "/elsewhere/x.pdf,2026-11-05T10:00:00+01:00,erik"]
    first = import_audit_log(cat, log)
    assert (first.lines, first.recorded, first.repeated, first.unknown, first.unknown_examples) == (
        6, 5, 0, 1, ["/elsewhere/x.pdf"])
    assert (import_audit_log(cat, log).recorded, import_audit_log(cat, log).repeated) == (0, 5)
    [row] = Inventory(cat).files()
    assert recent_accesses(cat, NOW) == {row.id: 3}
    assert update_importance(cat, NOW) == 1
    assert Inventory(cat).files()[0].importance == pytest.approx(importance_of(LONG_AGO, 3, NOW), abs=1e-6)
    assert update_importance(cat, NOW) == 0


@pytest.mark.parametrize("log, refusal", [
    ("file,when\n/a,2026-11-03T09:15:00Z\n", "the log needs a first line naming its columns, with path and time; "
                                             "user may be there too"),
    ("path,time\n/a,2026-11-03T09:15:00Z\n/b,2026-11-03T09:15:00\n",
     "line 3: the time 2026-11-03T09:15:00 has no time zone, such as Z or +01:00"),
    ("path,time\n/a,yesterday\n", "line 2: 'yesterday' is not a time like 2026-11-03T09:15:00Z")])
def test_an_audit_log_with_a_line_that_cannot_be_read_is_refused_whole(cat, tmp_path, log, refusal):
    team, note = old_note(tmp_path)
    scan_place(cat, team, name="Team site")
    with pytest.raises(AuditRefused) as refused:
        import_audit_log(cat, log.replace("/a", str(note)).splitlines())
    assert str(refused.value) == refusal
    assert recent_accesses(cat, NOW) == {}


def test_the_settings_page_and_the_command_line_import_a_log_and_importance_follows(db, tmp_path, capsys):
    team, note = old_note(tmp_path)
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out", engines=local_engines())
    recent = datetime.now(UTC) - timedelta(days=1)
    log = f"path,time,user\n{note},{recent.isoformat()},anna\n{note},{(recent - timedelta(hours=1)).isoformat()},erik\n"
    with TestClient(app, base_url=LOCAL) as client:
        client.post("/api/scan", json={"path": str(team), "name": "Team site"})
        before = _importance(db)
        reply = client.post("/api/settings/access-log", files={"log": ("access.csv", log.encode())}).json()
        assert reply == {"lines": 2, "recorded": 2, "repeated": 0, "unknown": 0, "unknown_examples": []}
        assert _importance(db) > before
        bad = client.post("/api/settings/access-log", files={"log": ("access.csv", b"\xff\xfe\x00")})
        assert (bad.status_code, bad.json()["detail"]) == (400, "the log is not text in UTF-8; export it as a CSV file")
        refused = client.post("/api/settings/access-log", files={"log": ("access.csv", b"name\n/a\n")})
        assert refused.status_code == 422
    path = tmp_path / "access.csv"
    path.write_text(log + "/elsewhere/x.pdf,2026-11-05T10:00:00Z,anna\n")
    capsys.readouterr()
    assert main(["--data", str(tmp_path / "data"), "access-log", str(path)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "3 lines: 0 openings recorded, 2 imported before, 1 not a scanned file", "  not scanned: /elsewhere/x.pdf"]


def _importance(db) -> float:
    with connect(db) as conn:
        return conn.execute("SELECT importance FROM files").fetchone()[0]


def test_opening_a_file_in_the_viewer_counts_for_its_copy_in_the_place_once_in_ten_minutes(db, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out", engines=local_engines())
    with TestClient(app, base_url=LOCAL) as client:
        client.post("/api/scan", json={"path": str(team), "name": "Team site"})
        client.post("/api/add", json={"path": str(team / "Roadmap.pdf")})
        end = time.monotonic() + 30
        while client.get("/api/jobs").json()[0]["status"] not in ("done", "failed") and time.monotonic() < end:
            time.sleep(0.1)
        [item] = client.get("/api/items").json()
        client.get(f"/api/items/{item['id']}")
        client.get(f"/api/items/{item['id']}")
    with connect(db) as conn:
        rows = conn.execute("SELECT f.path, a.source FROM file_accesses a JOIN files f ON f.id = a.file_id").fetchall()
    assert rows == [(str((team / "Roadmap.pdf").resolve()), "viewer")]
