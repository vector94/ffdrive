from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from conftest import place_with
from fakes import speaking
from signing_in import signed_in
from ffdrive.cleanup.rules import cleanup_rules, set_cleanup_rules
from ffdrive.cli import main as cli_main
from ffdrive.core.catalogue import Catalogue
from ffdrive.web.app import create_app

LOCAL = "http://127.0.0.1"


def app(tmp_path) -> TestClient:
    return signed_in(TestClient(
        create_app(
            data_dir=tmp_path / "data",
            out_dir=tmp_path / "data" / "out",
            engines=speaking(),
            cleanup_every_s=3600.0,
        ),
        base_url=LOCAL,
    ))


def test_leaver_cleanup_removes_safe_copies_and_protects_only_copies_and_handover_keepers(
    db, samples, tmp_path, capsys
):
    team = place_with(tmp_path / "team", samples.pdf)
    leaver_drive = place_with(tmp_path / "erik_drive", samples.pdf_copy)
    # Two identical copies that exist ONLY inside Erik's drive -> 1 must stay in only_copies (N1.1), 1 safe to remove.
    (leaver_drive / "handover-notes-a.txt").write_text("critical RAN handover notes for Q4", encoding="utf-8")
    (leaver_drive / "handover-notes-b.txt").write_text("critical RAN handover notes for Q4", encoding="utf-8")
    # A single unique file with no other copy anywhere -> must stay in only_copies.
    (leaver_drive / "sole-design.txt").write_text("only copy of radio design draft", encoding="utf-8")

    with app(tmp_path) as client:
        client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"})
        client.post("/api/scan", json={"path": str(leaver_drive), "name": "Erik drive", "kind": "personal_drive"})

        # Clear automatic proposals first so we test leaver proposals cleanly.
        existing_ids = [m["id"] for m in client.get("/api/cleanup/marks?status=proposed").json()]
        if existing_ids:
            # Decline nothing — withdraw them via DB so leaver propose can create fresh 'leaver' marks.
            cat = Catalogue.open(db)
            try:
                cat.connection.execute("UPDATE cleanup_marks SET status = 'withdrawn'")
                # Also mark one file unreadable in Erik's drive to verify 8.8 separation.
                cat.connection.execute(
                    "UPDATE files SET owner = 'erik' WHERE path LIKE %s",
                    (f"{leaver_drive.resolve()}%",),
                )
                cat.connection.execute(
                    "INSERT INTO files (place_id, path, size_bytes, state, note, owner) "
                    "SELECT id, %s, 512, 'unreadable', 'encrypted archive', 'erik' FROM places WHERE name = 'Erik drive'",
                    (str((leaver_drive / "locked.zip").resolve()),),
                )
            finally:
                cat.close()

        targets = client.get("/api/cleanup/leaver/targets").json()
        assert any(o["owner"] == "erik" for o in targets["owners"])
        assert targets["places"][0]["name"] == "Erik drive"

        report = client.get("/api/cleanup/leaver", params={"owner": "erik", "place": "Erik drive"}).json()
        safe_names = {Path(s["path"]).name for s in report["safe_to_remove"]}
        only_names = {Path(o["path"]).name for o in report["only_copies"]}
        unreadable_names = {Path(u["path"]).name for u in report["unreadable"]}

        assert "Roadmap (1).pdf" in safe_names
        assert len(safe_names & {"handover-notes-a.txt", "handover-notes-b.txt"}) == 1
        assert len(only_names & {"handover-notes-a.txt", "handover-notes-b.txt"}) == 1
        assert "sole-design.txt" in only_names
        assert unreadable_names == {"locked.zip"}

        proposed = client.post(
            "/api/cleanup/leaver/propose",
            json={"owner": "erik", "place": "Erik drive"},
        ).json()
        added_names = {Path(m["path"]).name for m in proposed["added"]}
        assert added_names == safe_names
        assert all(m["why"] == "leaver" and m["action"] == "delete" for m in proposed["added"])

    # Verify CLI `ffdrive cleanup leaver` works cleanly too.
    rc = cli_main(["--data", str(tmp_path / "data"), "cleanup", "leaver", "--owner", "erik"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "only copies — kept untouched for handover (N1.1)" in out
    assert "sole-design.txt" in out


def test_important_lock_withdraws_proposals_prefers_keeping_copy_and_survives_rescan(db, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    home_copy = (home / "Roadmap (1).pdf").resolve()

    with app(tmp_path) as client:
        client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"})
        client.post("/api/scan", json={"path": str(home), "name": "Personal drive", "kind": "personal_drive"})

        before = [m["path"] for m in client.get("/api/cleanup/marks?status=proposed").json()]
        assert str(home_copy) in before

        locked = client.post(
            "/api/cleanup/important",
            json={"path": str(home_copy), "important": True, "note": "Customer-signed copy"},
        )
        assert locked.status_code == 200
        assert locked.json()["important"] is True
        assert locked.json()["important_note"] == "Customer-signed copy"

        # Now the important copy in Personal drive is the kept copy, and Team site's copy is the duplicate proposed!
        after_marks = client.get("/api/cleanup/marks?status=proposed").json()
        assert [m["path"] for m in after_marks] == [str((team / "Roadmap.pdf").resolve())]
        assert client.get("/api/duplicates").json()[0]["keep"]["path"] == str(home_copy)

        # Rescanning Personal drive preserves the important lock and note.
        client.post("/api/scan", json={"path": str(home), "name": "Personal drive", "kind": "personal_drive"})
        important_list = client.get("/api/cleanup/important").json()
        assert len(important_list) == 1
        assert important_list[0]["path"] == str(home_copy)
        assert important_list[0]["important_note"] == "Customer-signed copy"

        # Folder map exposes important: True on the file leaf.
        trees = {t["name"]: t["tree"] for t in client.get("/api/tree").json()}
        assert trees["Personal drive"]["items"][0]["important"] is True


def test_governance_rules_preview_save_and_place_access_editor(db, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    (home / "keep-contract.txt").resize if False else (home / "keep-contract.txt").write_text("", encoding="utf-8")

    with app(tmp_path) as client:
        client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"})
        client.post("/api/scan", json={"path": str(home), "name": "Personal drive", "kind": "personal_drive"})

        initial = client.get("/api/settings").json()
        assert initial["rules"]["unchanged_days"] == 365

        # Preview protecting Personal drive before saving: proposals drop to 0 without changing DB yet.
        preview = client.post(
            "/api/settings/rules/preview",
            json={"protected_places": ["Personal drive"]},
        )
        assert preview.status_code == 200
        assert preview.json()["would_propose_files"] == 0
        assert preview.json()["protected_files"] >= 1
        # Still 2 proposed marks in DB because preview does not save.
        assert len(client.get("/api/cleanup/marks?status=proposed").json()) == 2

        # Save glob rule protecting *contract* and verify proposals refresh immediately.
        saved = client.put(
            "/api/settings/rules",
            json={"important_globs": ["*contract*"], "unchanged_days": 180},
        )
        assert saved.status_code == 200
        assert saved.json()["unchanged_days"] == 180
        remaining = [Path(m["path"]).name for m in client.get("/api/cleanup/marks?status=proposed").json()]
        assert "keep-contract.txt" not in remaining
        assert "Roadmap (1).pdf" in remaining

        # Update place access (N2.2) and verify settings reflect it and outbox queued changes.
        acl = client.put(
            "/api/settings/places-access",
            json={"name": "Team site", "principals": ["ran-team", "alice"]},
        )
        assert acl.status_code == 200
        assert acl.json()["principals"] == ["alice", "ran-team"]
        assert acl.json()["affected_contents"] == 1
        places_acl = {p["name"]: p["principals"] for p in client.get("/api/settings").json()["places"]}
        assert places_acl["Team site"] == ["alice", "ran-team"]


def test_saving_the_rules_records_who_saved_them_and_when(cat):
    when = datetime(2026, 11, 13, 9, 30, tzinfo=UTC)
    assert (cleanup_rules(cat).changed_by, cleanup_rules(cat).changed_at) == (None, None)
    saved = set_cleanup_rules(cat, unchanged_days=200, changed_by="anna", changed_at=when)
    assert (saved.changed_by, saved.changed_at) == ("anna", when)
    loaded = cleanup_rules(cat)
    assert (loaded.changed_by, loaded.changed_at) == ("anna", when)
