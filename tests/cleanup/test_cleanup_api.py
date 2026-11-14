import time
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from conftest import place_with
from fakes import speaking
from signing_in import signed_in
from ffdrive.web.app import create_app

LOCAL = "http://127.0.0.1"


@pytest.fixture
def folders(samples, tmp_path):
    """Roadmap.pdf in Team site; its copy and an empty file in Personal drive."""
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    (home / "empty.txt").touch()
    return team, home


def app(tmp_path, every_s: float = 3600.0, name: str = "admin") -> TestClient:
    """The app, with a browser signed in to the admin `name`."""
    return signed_in(TestClient(create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out",
                                           engines=speaking(), cleanup_every_s=every_s), base_url=LOCAL), name)


def scanned(client, folders):
    team, home = folders
    client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"})
    client.post("/api/scan", json={"path": str(home), "name": "Personal drive", "kind": "personal_drive"})


def test_proposals_come_with_why_their_effects_and_the_space_they_free(db, folders, samples, tmp_path):
    with app(tmp_path) as client:
        scanned(client, folders)
        # Scanning already flags files automatically for clean-up; proposing again updates them in place.
        marks = {m["path"].rsplit("/", 1)[1]: m for m in client.get("/api/cleanup/marks?status=proposed").json()}
        assert set(marks) == {"Roadmap (1).pdf", "empty.txt"}
        assert client.post("/api/cleanup/propose").json() == {"added": 0, "updated": 2, "withdrawn": 0}
        marks = {m["path"].rsplit("/", 1)[1]: m for m in client.get("/api/cleanup/marks?status=proposed").json()}
        copy = marks["Roadmap (1).pdf"]
        assert {k: copy[k] for k in ("action", "what", "why", "reason", "freed_bytes", "freed_estimated", "status",
                                     "proposed_by")} == {
            "action": "delete", "what": "delete", "why": "copy", "reason": "an exact copy of Roadmap.pdf in Team site",
            "freed_bytes": samples.pdf.stat().st_size, "freed_estimated": False, "status": "proposed",
            "proposed_by": "ffdrive"}
        assert copy["keep_path"] == str((folders[0] / "Roadmap.pdf").resolve())
        assert marks["empty.txt"]["reason"] == "an empty file"
        # Forgetting a place withdraws ffdrive's open proposals for files that were in it.
        client.delete("/api/places/Personal drive")
        assert client.get("/api/cleanup/marks?status=proposed").json() == []


def test_the_page_gets_the_proposals_in_a_duplicate_group_a_downgrade_group_and_empty_files(db, folders, samples,
                                                                                            tmp_path):
    team, home = folders
    with app(tmp_path) as client:
        scanned(client, folders)
        reply = client.get("/api/cleanup/proposals").json()
    [group] = reply["duplicates"]
    assert {k: group[k] for k in ("keep_path", "keep_place", "size_bytes", "files", "freed_bytes")} == {
        "keep_path": str((team / "Roadmap.pdf").resolve()), "keep_place": "Team site",
        "size_bytes": max(samples.pdf.stat().st_size, samples.pdf_copy.stat().st_size), "files": 2,
        "freed_bytes": samples.pdf.stat().st_size}
    assert [(c["path"], c["size_bytes"]) for c in group["copies"]] == [
        (str((home / "Roadmap (1).pdf").resolve()), samples.pdf_copy.stat().st_size)]
    assert reply["downgrades"] == []
    assert [(m["path"], m["reason"]) for m in reply["empty"]] == [(str((home / "empty.txt").resolve()), "an empty file")]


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
            {"path": str(team / "nowhere.pdf"), "action": "delete"})]
        assert [(r.status_code, r.json()["detail"]) for r in refusals] == [
            (409, "only a recording can be changed to keep only the text and slides"),
            (409, f"{(team / 'nowhere.pdf').resolve()} is not a file found in a scanned place")]
        last = client.post("/api/cleanup/marks", json={"path": str(team / "Roadmap.pdf"), "action": "delete"})
        assert (last.status_code, last.json()["detail"]) == (
            409, "every other copy is already marked for deletion, so it is the last one: ffdrive never deletes it")
        made = client.post("/api/cleanup/marks", json={"path": str(home / "empty.txt"), "action": "delete"})
        assert made.status_code == 409 and made.json()["detail"].startswith("it already has a mark")


def test_the_page_lists_what_a_proposal_can_become_and_changes_it(db, folders, samples, tmp_path):
    with app(tmp_path) as client:
        scanned(client, folders)
        copy = next(m for m in client.get("/api/cleanup/marks?status=proposed").json() if m["why"] == "copy")
        choices = client.get(f"/api/cleanup/marks/{copy['id']}/choices").json()
        assert choices == [{"action": "delete", "level": None, "target": None, "what": "delete",
                            "effects": copy["effects"], "freed_bytes": copy["freed_bytes"], "freed_estimated": False,
                            "current": True}]
        refused = client.post(f"/api/cleanup/marks/{copy['id']}/change",
                              json={"action": "downgrade", "level": "C", "target": 720})
        assert (refused.status_code, refused.json()["detail"]) == (
            409, "Roadmap (1).pdf cannot be changed to shrink to 720p; it can be changed to delete")
        changed = client.post(f"/api/cleanup/marks/{copy['id']}/change", json={"action": "delete"}).json()
        assert changed["changed_by"] is not None and changed["what"] == "delete"
        assert client.get("/api/cleanup/marks/999999/choices").status_code == 404
        client.post("/api/cleanup/approve", json={"ids": [copy["id"]]})
        late = client.get(f"/api/cleanup/marks/{copy['id']}/choices")
        assert (late.status_code, late.json()["detail"]) == (
            409, f"mark {copy['id']} is approved; only a proposed mark can be changed")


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


def test_the_page_lists_the_bin_restores_from_it_and_sets_how_long_it_keeps_files(db, folders, samples, tmp_path):
    team, home = folders
    with app(tmp_path) as client:
        scanned(client, folders)
        copy = next(m for m in client.get("/api/cleanup/marks?status=proposed").json() if m["why"] == "copy")
        client.post("/api/cleanup/approve", json={"ids": [copy["id"]], "due_on": "2000-01-01"})
        client.post("/api/cleanup/run")
        held = client.get("/api/cleanup/bin").json()
        assert (held["held_bytes"], held["days"]) == (samples.pdf.stat().st_size, {"copies": 30, "replaced": 90})
        [entry] = held["files"]
        assert {k: entry[k] for k in ("mark_id", "kind", "path", "place_name", "size_bytes", "pointer_path")} == {
            "mark_id": copy["id"], "kind": "copy", "path": str((home / "Roadmap (1).pdf").resolve()),
            "place_name": "Personal drive", "size_bytes": samples.pdf.stat().st_size,
            "pointer_path": str((home / "Roadmap (1).pdf.ffdrive.html").resolve())}
        days = client.put("/api/cleanup/bin/days", json={"copies": 60})
        assert days.json() == {"copies": 60, "replaced": 90}
        wrong = client.put("/api/cleanup/bin/days", json={"replaced": 0})
        assert (wrong.status_code, wrong.json()["detail"]) == (422, "the bin keeps files between 1 and 3650 days")
        [restored] = client.post("/api/cleanup/restore", json={"ids": [copy["id"]]}).json()
        assert restored["status"] == "restored" and (home / "Roadmap (1).pdf").exists()
        assert client.get("/api/cleanup/bin").json()["files"] == []
        again = client.post("/api/cleanup/restore", json={"ids": [copy["id"]]})
        assert (again.status_code, again.json()["detail"]) == (409, f"mark {copy['id']} has nothing in the bin to restore")


def test_each_step_taken_in_the_app_is_recorded_as_the_signed_in_admins(db, folders, tmp_path):
    """Who did it is the account signed in, not the computer's user; the command line keeps that, having no sign-in."""
    team, home = folders
    with app(tmp_path, name="Ada") as client:
        scanned(client, folders)  # ffdrive proposes deleting the copy and the empty file itself
        proposed = {m["why"]: m for m in client.get("/api/cleanup/marks?status=proposed").json()}
        copy, empty = proposed["copy"], proposed["empty"]
        changed = client.post(f"/api/cleanup/marks/{copy['id']}/change", json={"action": "delete"}).json()
        client.post("/api/cleanup/decline", json={"ids": [empty["id"]]})
        own = client.post("/api/cleanup/marks", json={"path": str(home / "empty.txt"), "action": "delete"}).json()
        [approved] = client.post("/api/cleanup/approve", json={"ids": [own["id"]]}).json()  # due in a week
        client.post("/api/cleanup/cancel", json={"ids": [own["id"]]})
        client.post("/api/cleanup/approve", json={"ids": [copy["id"]], "due_on": "2000-01-01"})
        client.post("/api/cleanup/run")
        client.post("/api/cleanup/restore", json={"ids": [copy["id"]]})
        history = {mark["id"]: [(e["event"], e["by_whom"]) for e in
                                client.get(f"/api/cleanup/marks/{mark['id']}/history").json()]
                   for mark in (copy, empty, own)}
    assert (changed["changed_by"], own["proposed_by"], approved["approved_by"]) == ("Ada", "Ada", "Ada")
    assert history[copy["id"]] == [("proposed", "ffdrive"), ("changed", "Ada"), ("approved", "Ada"),
                                   ("started", "Ada"), ("done", "Ada"), ("restored", "Ada")]
    assert history[empty["id"]] == [("proposed", "ffdrive"), ("declined", "Ada")]
    assert history[own["id"]] == [("proposed", "Ada"), ("approved", "Ada"), ("cancelled", "Ada")]


def test_approve_and_run_and_expedite_carry_out_without_waiting_days(db, folders, tmp_path):
    team, home = folders
    with app(tmp_path) as client:
        scanned(client, folders)
        marks = {m["path"].rsplit("/", 1)[1]: m for m in client.get("/api/cleanup/marks?status=proposed").json()}
        copy_id, empty_id = marks["Roadmap (1).pdf"]["id"], marks["empty.txt"]["id"]
        done = client.post("/api/cleanup/approve-and-run", json={"ids": [copy_id]}).json()
        assert [m["id"] for m in done] == [copy_id] and done[0]["status"] == "done"
        assert not (home / "Roadmap (1).pdf").exists()

        # Standard approval waits 7 days; expedite brings it forward so /run carries it out right away.
        client.post("/api/cleanup/approve", json={"ids": [empty_id]})
        assert client.post("/api/cleanup/run").json() == []
        expedited = client.post("/api/cleanup/expedite", json={"ids": [empty_id]}).json()
        assert expedited[0]["status"] == "approved"
        ran = client.post("/api/cleanup/run").json()
        assert [m["id"] for m in ran] == [empty_id] and ran[0]["status"] == "done"


def test_owner_notices_group_marks_by_owner_and_let_owner_keep_original(db, folders, tmp_path):
    with app(tmp_path) as client:
        scanned(client, folders)
        notices = client.get("/api/cleanup/notices").json()
        assert len(notices) == 1
        notice = notices[0]
        assert notice["files"] == 2 and "bin" in notice["message"].lower()
        first_id, second_id = [item["mark_id"] for item in notice["items"]]

        # Keeping a proposed mark declines it; keeping an approved mark cancels it (8.10).
        client.post("/api/cleanup/approve", json={"ids": [second_id]})
        kept = client.post("/api/cleanup/keep", json={"ids": [first_id, second_id]}).json()
        assert [m["status"] for m in kept] == ["declined", "cancelled"]
        assert client.get("/api/cleanup/notices").json() == []


def test_declining_with_ask_again_days_answers_the_day_it_asks_again(db, folders, tmp_path):
    with app(tmp_path) as client:
        scanned(client, folders)
        first_id = client.get("/api/cleanup/marks?status=proposed").json()[0]["id"]
        reply = client.post("/api/cleanup/decline", json={"ids": [first_id], "ask_again_days": 30})
        assert reply.status_code == 200
        [declined_mark] = reply.json()
        assert declined_mark["status"] == "declined"
        ask_again = datetime.fromisoformat(declined_mark["ask_again_at"])
        expected = datetime.now(UTC) + timedelta(days=30)
        assert abs((ask_again - expected).total_seconds()) < 60


def test_ask_again_days_go_from_1_to_3650(db, folders, tmp_path):
    with app(tmp_path) as client:
        scanned(client, folders)
        first_id = client.get("/api/cleanup/marks?status=proposed").json()[0]["id"]
        assert client.post("/api/cleanup/decline", json={"ids": [first_id], "ask_again_days": 0}).status_code == 422
        assert client.post("/api/cleanup/decline", json={"ids": [first_id], "ask_again_days": 3651}).status_code == 422


def test_the_admin_keeps_several_copies_or_deletes_every_one_when_approving(db, folders, tmp_path):
    with app(tmp_path) as client:
        scanned(client, folders)
        [group] = client.get("/api/cleanup/proposals").json()["duplicates"]
        [copy] = group["copies"]
        assert group["keep_path"].endswith("team/Roadmap.pdf") and group["keep_bytes"] == copy["size_bytes"]
        both = [{"file_id": group["keep_file_id"], "keep": True}, {"file_id": copy["file_id"], "keep": True}]
        assert client.post("/api/cleanup/approve", json={"ids": [], "copies": both}).json() == []
        declined = client.get("/api/cleanup/marks?status=declined").json()  # kept: not proposed again
        assert [m["path"].rsplit("/", 1)[1] for m in declined] == ["Roadmap (1).pdf"]
        none = [{"file_id": group["keep_file_id"], "keep": False}, {"file_id": copy["file_id"], "keep": False}]
        approved = client.post("/api/cleanup/approve", json={"ids": [], "copies": none}).json()
        assert sorted((m["why"], m["keep_path"], m["status"]) for m in approved) == [
            ("all_copies", None, "approved")] * 2  # the admin's own decision: every copy goes


def test_approving_and_carrying_out_at_once_applies_the_choices_on_the_copies(db, folders, tmp_path):
    with app(tmp_path) as client:
        scanned(client, folders)
        [group] = client.get("/api/cleanup/proposals").json()["duplicates"]
        [copy] = group["copies"]
        choices = [{"file_id": group["keep_file_id"], "keep": False}, {"file_id": copy["file_id"], "keep": True}]
        [done] = client.post("/api/cleanup/approve-and-run", json={"ids": [], "copies": choices}).json()
        assert (done["path"], done["status"]) == (group["keep_path"], "done")  # the copy kept, the other one gone


def test_a_folder_or_a_file_on_the_space_map_is_marked_important_and_unmarked(db, folders, tmp_path):
    with app(tmp_path) as client:
        scanned(client, folders)
        mark = {"place": "Personal drive", "path": "", "important": True}
        assert client.put("/api/important", json=mark).json() == {"files": 2, "changed": 2}
        assert sorted(f["path"].rsplit("/", 1)[1] for f in client.get("/api/cleanup/important").json()) == [
            "Roadmap (1).pdf", "empty.txt"]
        proposed = {m["path"].rsplit("/", 1)[1] for m in client.get("/api/cleanup/marks?status=proposed").json()}
        assert not proposed & {"Roadmap (1).pdf", "empty.txt"}  # the proposals followed: important files stay
        [home] = [p for p in client.get("/api/tree").json() if p["name"] == "Personal drive"]
        assert home["tree"]["important_files"] == 2 and all(item["important"] for item in home["tree"]["items"])

        unmark = {"place": "Personal drive", "path": "empty.txt", "important": False}
        assert client.put("/api/important", json=unmark).json() == {"files": 1, "changed": 1}
        assert [f["path"].rsplit("/", 1)[1] for f in client.get("/api/cleanup/important").json()] == ["Roadmap (1).pdf"]
        assert client.put("/api/important", json=unmark | {"path": "nothing.txt"}).status_code == 404
        assert client.put("/api/important", json=unmark | {"place": "Nowhere"}).status_code == 404
