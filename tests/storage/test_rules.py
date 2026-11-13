import re
import shutil
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import place_with
from ffdrive.db.inventory import Inventory
from ffdrive.db.marks import Marks
from ffdrive.db.rules import load_rules
from ffdrive.engines import Engines
from ffdrive.storage.duplicates import find_duplicates
from ffdrive.storage.rules import KINDS, RulesRefused, matching_rule, save_rules
from ffdrive.storage.scan import scan_place
from ffdrive.storage.schedule import FULL_GAP, PlaceSchedule, due_because, place_schedules, scan_due_places, set_schedule
from ffdrive.web.app import create_app

NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
LOCAL = "http://127.0.0.1"


def rules(cat, **changes):
    return save_rules(cat, replace(load_rules(cat), **changes), "anna", NOW)


def test_the_rules_start_with_the_default_numbers_and_are_kept_with_who_saved_them(cat):
    start = load_rules(cat)
    assert (start.large_bytes["recording"], start.large_bytes["image"], start.leave_alone_from, start.skip_rules,
            start.changed_by) == (200_000_000, 5_000_000, 0.5, (), None)
    saved = rules(cat, large_bytes=dict.fromkeys(KINDS, 1_000), leave_alone_from=0.7,
                  skip_rules=("node_modules", "*.tmp"), important_rules=("*contract*", "Resumes/"))
    assert saved == load_rules(cat)
    assert (saved.large_bytes["pdf"], saved.leave_alone_from, saved.skip_rules, saved.important_rules,
            saved.changed_by, saved.changed_at) == (
        1_000, pytest.approx(0.7), ("node_modules", "*.tmp"), ("*contract*", "Resumes/"), "anna", NOW)


@pytest.mark.parametrize("changes, refusal", [
    ({"large_bytes": {"pdf": 1}}, "a large-file size is needed for each of recording, pdf, document, image, other"),
    ({"large_bytes": dict.fromkeys(KINDS, 0)}, "the large-file size for recording must be more than 0"),
    ({"leave_alone_from": 1.5}, "the importance cut-off must be more than 0 and at most 1"),
    ({"skip_rules": (" *.tmp",)}, "a skip rule cannot be empty or start or end with a space: ' *.tmp'"),
    ({"important_rules": ("*",)}, "the important rule '*' would take in every file"),
    ({"skip_rules": ("*.tmp", "*.tmp")}, "a skip rule is written twice")])
def test_rules_that_cannot_be_used_are_refused_and_nothing_changes(cat, changes, refusal):
    before = load_rules(cat)
    with pytest.raises(RulesRefused, match=f"^{re.escape(refusal)}$"):
        rules(cat, **changes)
    assert load_rules(cat) == before


def test_a_rule_is_a_name_pattern_for_the_file_or_any_folder_above_it_and_a_slash_means_folders_only():
    root = Path("/team")
    assert matching_rule(("*.TMP",), root, root / "a" / "b.tmp") == "*.TMP"
    assert matching_rule(("node_modules",), root, root / "app" / "node_modules" / "x.js") == "node_modules"
    assert matching_rule(("Resumes/",), root, root / "HR" / "resumes" / "Anna.pdf") == "Resumes/"
    assert matching_rule(("Resumes/",), root, root / "HR" / "Resumes") is None
    assert matching_rule(("team",), root, root / "notes.txt") is None
    assert matching_rule(("*contract*", "*.pdf"), root, root / "Signed Contract.pdf") == "*contract*"


def test_a_scan_leaves_out_what_the_skip_rules_match_and_drops_what_it_held_of_them(cat, tmp_path):
    team = place_with(tmp_path / "team", notes="minutes")
    (team / "app" / "node_modules").mkdir(parents=True)
    (team / "app" / "node_modules" / "lib.js").write_text("x")
    (team / "app" / "main.js").write_text("y")
    (team / "~$report.docx").write_text("lock")
    first = scan_place(cat, team, name="Team site")
    assert (first.files, first.skipped) == (4, 0)
    rules(cat, skip_rules=("node_modules", "~$*"))
    second = scan_place(cat, team, name="Team site")
    assert (second.files, second.skipped, second.removed) == (2, 2, 0)
    names = sorted(row.path.name for row in Inventory(cat).files(("active", "removed", "empty", "unreadable")))
    assert names == ["main.js", "notes.txt"]
    assert (team / "app" / "node_modules" / "lib.js").exists() and (team / "~$report.docx").exists()


def test_the_settings_page_reads_and_saves_the_rules(db, tmp_path):
    team = place_with(tmp_path / "team", notes="minutes")
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out",
                     engines=Engines(embeddings=None, search_index=None, answers=None))
    with TestClient(app, base_url=LOCAL) as client:
        client.post("/api/scan", json={"path": str(team), "name": "Team site"})
        settings = client.get("/api/settings").json()
        assert settings["leave_alone_from"] == 0.5 and settings["changed_by"] is None
        saved = client.put("/api/settings", json=settings | {"leave_alone_from": 0.4, "important_rules": ["notes.txt"]})
        assert saved.status_code == 200 and saved.json()["leave_alone_from"] == pytest.approx(0.4)
        assert saved.json()["changed_by"]
        refused = client.put("/api/settings", json=settings | {"leave_alone_from": 0})
        assert (refused.status_code, refused.json()["detail"]) == (
            422, "the importance cut-off must be more than 0 and at most 1")

        [scans] = client.get("/api/settings/scans").json()
        assert (scans["name"], scans["scan_every_hours"], scans["scan_when_full_percent"]) == ("Team site", None, None)
        assert 0 < scans["drive_full_percent"] < 100 and scans["scanned_at"]
        changed = client.put("/api/settings/scans/Team site", json={"scan_every_hours": 24,
                                                                    "scan_when_full_percent": 85}).json()
        assert (changed["scan_every_hours"], changed["scan_when_full_percent"]) == (24, 85)
        too_full = client.put("/api/settings/scans/Team site", json={"scan_every_hours": None,
                                                                     "scan_when_full_percent": 100})
        assert (too_full.status_code, too_full.json()["detail"]) == (422, "the drive limit is a share from 1% to 99%")
        nowhere = client.put("/api/settings/scans/Nowhere", json={"scan_every_hours": 1, "scan_when_full_percent": None})
        assert (nowhere.status_code, nowhere.json()["detail"]) == (404, "no place called 'Nowhere'")


def test_important_rules_mark_matching_files_and_duplicates_keep_an_important_copy_first(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = tmp_path / "home"
    (home / "Contracts").mkdir(parents=True)
    (home / "Contracts" / "Roadmap (1).pdf").write_bytes(samples.pdf.read_bytes())

    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    [before_group] = find_duplicates(cat)
    assert before_group.keep.place_name == "Team site"

    rules(cat, important_rules=("Contracts/",))
    rows = {row.place_name: row for row in Inventory(cat).files()}
    assert (rows["Personal drive"].important_rule, rows["Personal drive"].is_important) == ("Contracts/", True)
    assert (rows["Team site"].important_rule, rows["Team site"].is_important) == (None, False)

    [after_group] = find_duplicates(cat)
    assert after_group.keep.place_name == "Personal drive"

    rules(cat, important_rules=())
    cleared = {row.place_name: row for row in Inventory(cat).files()}
    assert (cleared["Personal drive"].important_rule, cleared["Personal drive"].is_important) == (None, False)


def _schedule(**changes) -> PlaceSchedule:
    return replace(PlaceSchedule("Team site", Path("/team"), None, None, NOW - timedelta(hours=3), None, 50.0),
                   **changes)


def test_a_place_is_due_when_its_hours_have_passed_or_its_drive_is_past_the_limit_at_most_hourly():
    assert due_because(_schedule(), NOW) is None
    assert due_because(_schedule(scan_every_hours=2), NOW) == "its timed scan every 2 hours was due"
    assert due_because(_schedule(scan_every_hours=24, scanned_at=None), NOW) == "its timed scan every day was due"
    assert due_because(_schedule(scan_every_hours=4), NOW) is None
    assert due_because(_schedule(scan_when_full_percent=50), NOW) == (
        "its drive was 50% full, past the limit of 50%")
    assert due_because(_schedule(scan_when_full_percent=60), NOW) is None
    assert due_because(_schedule(scan_when_full_percent=50, scanned_at=NOW - FULL_GAP / 2), NOW) is None
    assert due_because(_schedule(scan_when_full_percent=50, drive_full_percent=None), NOW) is None


def test_the_app_scans_each_due_place_proposes_again_and_notes_why_or_why_it_could_not(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home")
    gone = place_with(tmp_path / "gone", notes="minutes")
    for folder, name in ((team, "Team site"), (home, "Personal drive"), (gone, "Old share")):
        scan_place(cat, folder, name=name)
    set_schedule(cat, "Personal drive", None, 1)
    set_schedule(cat, "Team site", 6, None)
    set_schedule(cat, "Old share", 1, None)
    shutil.copy(samples.pdf_copy, home / "Roadmap (1).pdf")
    shutil.rmtree(gone)
    later = datetime.now(UTC) + 2 * FULL_GAP
    noted = dict(scan_due_places(cat, later))
    assert noted["Old share"].endswith(
        f"tried to scan because its timed scan every hour was due, but no such folder: {gone}")
    assert noted["Personal drive"].startswith(f"{later.astimezone():%d %b %Y %H:%M}: scanned because its drive was ")
    assert noted["Personal drive"].endswith("% full, past the limit of 1%: 1 files, 1 new, 0 changed, 0 removed")
    assert "Team site" not in noted
    assert [m.path.name for m in Marks(cat).all(("proposed",))] == ["Roadmap (1).pdf"]
    by_name = {s.name: s for s in place_schedules(cat)}
    assert by_name["Personal drive"].last_auto_scan == noted["Personal drive"]
    assert by_name["Old share"].drive_full_percent is None
    assert "Personal drive" not in dict(scan_due_places(cat, datetime.now(UTC) + FULL_GAP / 2))
