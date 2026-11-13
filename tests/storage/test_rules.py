import re
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import place_with
from ffdrive.db.inventory import Inventory
from ffdrive.db.rules import load_rules
from ffdrive.engines import Engines
from ffdrive.storage.duplicates import find_duplicates
from ffdrive.storage.rules import KINDS, RulesRefused, matching_rule, save_rules
from ffdrive.storage.scan import scan_place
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
