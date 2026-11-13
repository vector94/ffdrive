"""The bin (8.6) and the pointers left in a copy's place (8.5): clean-up never deletes outright. What it takes out of
storage waits in the bin, where it can be restored, until its time is over: 30 days for copies and empty files, 90
for originals replaced by a smaller version; the admin can change both."""

import html
import os
from datetime import timedelta

import pikepdf
import pytest

from conftest import place_with
from cleanup_helpers import EVERY_SIZE, NOW, aged, photo, rated
from ffdrive.cleanup.bin import (BIN_DAYS, POINTER_SUFFIX, bin_days, held, held_bytes, purge_due, restore,
                                 set_bin_days)
from ffdrive.cleanup.carry import CleanupRefused, approve, run_due
from ffdrive.cleanup.marks import Marks
from ffdrive.cleanup.propose import change_mark, refresh_proposals
from ffdrive.cli import main
from ffdrive.storage.inventory import Inventory
from ffdrive.processing.pdfs import add_pdf
from ffdrive.processing.recordings import process_recording
from ffdrive.core.probe import sha256_of
from ffdrive.storage.savings import savings_report
from ffdrive.storage.scan import scan_place

DAY_7, DAY_30 = NOW + timedelta(days=7), NOW + timedelta(days=30)


@pytest.fixture
def copies(cat, samples, tmp_path):
    """Roadmap.pdf on the team site, and an exact copy in a personal drive, proposed for deletion and approved."""
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    refresh_proposals(cat, NOW)
    [mark] = Marks(cat).all(("proposed",))
    approve(cat, [mark.id], "anna", NOW)
    return team / "Roadmap.pdf", home / "Roadmap (1).pdf", mark


def binned(cat, copies, tmp_path):
    kept, copy, mark = copies
    [done] = run_due(cat, tmp_path / "data", DAY_7, "anna")
    return kept, copy, done


# --- a copy -------------------------------------------------------------------------------------------------------

def test_a_copy_goes_to_the_bin_and_a_pointer_to_the_kept_copy_takes_its_place(cat, copies, samples, tmp_path):  # 8.5
    kept, copy, done = binned(cat, copies, tmp_path)
    pointer = copy.with_name(copy.name + POINTER_SUFFIX)
    assert (done.status, done.outcome) == ("done", f"moved to the bin; {pointer.name} points to {kept.resolve()}")
    assert not copy.exists() and kept.exists() and pointer.is_file()
    [entry] = held(cat)
    assert (entry.mark_id, entry.kind, entry.path, entry.size_bytes) == (done.id, "copy", copy.resolve(),
                                                                         samples.pdf.stat().st_size)
    assert entry.bin_path == (tmp_path / "data" / "bin" / str(done.id) / copy.name).resolve()
    assert sha256_of(entry.bin_path) == sha256_of(samples.pdf)  # the very same bytes
    assert entry.keep_until == DAY_7 + timedelta(days=30)
    text = pointer.read_text(encoding="utf-8")
    assert html.escape(kept.resolve().as_uri()) in text and html.escape(str(kept.resolve())) in text
    assert "Team site" in text and f"{entry.keep_until:%d %B %Y}" in text
    [row] = Inventory(cat).files(("binned",))
    assert (row.path, row.note) == (copy.resolve(), "moved to the bin in clean-up")
    assert Inventory(cat).files(("removed",)) == []


def test_a_pointer_keeps_what_a_copy_with_the_same_content_was_saved_with(cat, samples, tmp_path):  # nothing is lost
    home = tmp_path / "home"
    home.mkdir()
    with pikepdf.open(samples.pdf) as pdf:
        pdf.docinfo["/ModDate"] = "D:20301231235959"
        pdf.save(home / "Roadmap saved again.pdf")
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    refresh_proposals(cat, NOW)
    approve(cat, [m.id for m in Marks(cat).all(("proposed",))], "anna", NOW)
    run_due(cat, tmp_path / "data", DAY_7, "anna")
    text = (home / f"Roadmap saved again.pdf{POINTER_SUFFIX}").read_text(encoding="utf-8")
    assert "ModDate" in text and "D:20301231235959" in text


def test_an_empty_file_goes_to_the_bin_with_no_pointer(cat, tmp_path):
    team = place_with(tmp_path / "team")
    (team / "empty.txt").touch()
    scan_place(cat, team, name="Team site", kind="shared_site")
    refresh_proposals(cat, NOW)
    approve(cat, [m.id for m in Marks(cat).all(("proposed",))], "anna", NOW)
    [done] = run_due(cat, tmp_path / "data", DAY_7, "anna")
    assert done.outcome == "moved to the bin"
    assert sorted(p.name for p in team.iterdir()) == [".DS_Store"]  # no pointer: there was nothing in it
    [entry] = held(cat)
    assert (entry.kind, entry.size_bytes, entry.keep_until) == ("copy", 0, DAY_7 + timedelta(days=30))


# --- originals replaced by a smaller version ----------------------------------------------------------------------

def test_a_recording_replaced_by_its_smaller_version_waits_in_the_bin_for_90_days(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.video_no_audio)
    aged(team / "no audio.mp4")
    scan_place(cat, team, name="Team site", kind="shared_site")
    process_recording(team / "no audio.mp4", catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    refresh_proposals(cat, NOW)
    [mark] = Marks(cat).all(("proposed",))
    change_mark(cat, mark.id, "downgrade", "A", None, "anna", NOW)
    approve(cat, [mark.id], "anna", NOW)
    [done] = run_due(cat, tmp_path / "data", DAY_30, "anna")
    assert done.outcome == "replaced by no audio.ffdrive; the recording is in the bin"
    assert sorted(p.name for p in team.iterdir() if not p.name.startswith(".")) == ["no audio.ffdrive"]
    [entry] = held(cat)
    assert (entry.kind, entry.placed_path, entry.keep_until) == (
        "replaced", (team / "no audio.ffdrive").resolve(), DAY_30 + timedelta(days=90))
    assert sha256_of(entry.bin_path) == sha256_of(samples.video_no_audio)


def test_a_file_made_smaller_in_its_place_keeps_its_original_in_the_bin(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    site = photo(team / "site.png", size=(2000, 1600))
    original = sha256_of(site)
    scan_place(cat, team, name="Team site", kind="shared_site")
    rated(cat, 0.1)
    refresh_proposals(cat, NOW, large_bytes=EVERY_SIZE)
    approve(cat, [m.id for m in Marks(cat).all(("proposed",))], "anna", NOW)
    [done] = run_due(cat, tmp_path / "data", DAY_30, "anna")
    assert done.status == "done" and done.outcome.endswith("; the original is in the bin")
    [entry] = held(cat)
    assert (entry.kind, entry.placed_path, sha256_of(entry.bin_path)) == ("replaced", site.resolve(), original)
    assert sha256_of(site) != original  # the smaller one, under the same name


# --- restoring ----------------------------------------------------------------------------------------------------

def test_a_copy_is_restored_in_its_place_and_its_pointer_goes(cat, copies, samples, tmp_path):  # 8.6
    kept, copy, done = binned(cat, copies, tmp_path)
    [restored] = restore(cat, [done.id], "anna", DAY_7 + timedelta(days=3))
    assert (restored.status, restored.id) == ("restored", done.id)
    assert copy.exists() and sha256_of(copy) == sha256_of(samples.pdf)
    assert not copy.with_name(copy.name + POINTER_SUFFIX).exists()
    assert held(cat) == [] and not (tmp_path / "data" / "bin" / str(done.id)).exists()
    [row] = [r for r in Inventory(cat).files(("active",)) if r.path == copy.resolve()]
    assert row.note is None
    assert [e.event for e in Marks(cat).history(done.id)][-2:] == ["done", "restored"]


def test_a_replaced_recording_is_restored_and_the_smaller_version_placed_beside_it_goes(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.video_no_audio)
    aged(team / "no audio.mp4")
    scan_place(cat, team, name="Team site", kind="shared_site")
    process_recording(team / "no audio.mp4", catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    refresh_proposals(cat, NOW)
    [mark] = Marks(cat).all(("proposed",))
    change_mark(cat, mark.id, "downgrade", "A", None, "anna", NOW)
    approve(cat, [mark.id], "anna", NOW)
    run_due(cat, tmp_path / "data", DAY_30, "anna")
    restore(cat, [mark.id], "anna", DAY_30)
    assert sorted(p.name for p in team.iterdir() if not p.name.startswith(".")) == ["no audio.mp4"]
    assert sha256_of(team / "no audio.mp4") == sha256_of(samples.video_no_audio)
    assert (tmp_path / "out" / "no audio.ffdrive").is_dir()  # ffdrive's own copy of the smaller version stays


def test_a_file_made_smaller_is_restored_as_it_was(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    site = photo(team / "site.png", size=(2000, 1600))
    before = site.read_bytes()
    scan_place(cat, team, name="Team site", kind="shared_site")
    rated(cat, 0.1)
    refresh_proposals(cat, NOW, large_bytes=EVERY_SIZE)
    approve(cat, [m.id for m in Marks(cat).all(("proposed",))], "anna", NOW)
    [done] = run_due(cat, tmp_path / "data", DAY_30, "anna")
    restore(cat, [done.id], "anna", DAY_30)
    assert site.read_bytes() == before


def test_a_file_is_never_restored_over_another_file_in_its_place(cat, copies, tmp_path):
    kept, copy, done = binned(cat, copies, tmp_path)
    copy.write_bytes(b"a new file someone saved here")
    with pytest.raises(CleanupRefused, match="something else is in its place now: move it away first"):
        restore(cat, [done.id], "anna", DAY_7)
    assert copy.read_bytes() == b"a new file someone saved here" and len(held(cat)) == 1


def test_only_what_is_in_the_bin_can_be_restored(cat, copies, tmp_path):
    kept, copy, mark = copies
    with pytest.raises(CleanupRefused, match=f"mark {mark.id} has nothing in the bin"):
        restore(cat, [mark.id], "anna", NOW)  # approved, not carried out yet


# --- purging ------------------------------------------------------------------------------------------------------

def test_the_bin_keeps_a_copy_30_days_and_a_replaced_original_90_then_purges_them(cat, copies, tmp_path):
    team = tmp_path / "team"
    site = photo(team / "site.png", size=(2000, 1600))
    kept, copy, done = binned(cat, copies, tmp_path)
    scan_place(cat, team, name="Team site")
    rated(cat, 0.1, "site.png")
    refresh_proposals(cat, DAY_7, large_bytes=EVERY_SIZE)
    shrink = next(m for m in Marks(cat).all(("proposed",)) if m.path.name == "site.png")
    approve(cat, [shrink.id], "anna", DAY_7, due_at=DAY_7)
    run_due(cat, tmp_path / "data", DAY_7, "anna")
    assert purge_due(cat, DAY_7 + timedelta(days=30) - timedelta(seconds=1), "anna") == []
    [gone] = purge_due(cat, DAY_7 + timedelta(days=30), "anna")
    assert (gone.mark_id, gone.bin_path.exists()) == (done.id, False)
    assert [e.path.name for e in held(cat)] == ["site.png"]
    assert [e.event for e in Marks(cat).history(done.id)][-1] == "purged"
    assert [r.path.name for r in Inventory(cat).files(("removed",))] == ["Roadmap (1).pdf"]
    with pytest.raises(CleanupRefused, match=f"mark {done.id} has nothing in the bin"):
        restore(cat, [done.id], "anna", DAY_7 + timedelta(days=31))
    assert [e.path.name for e in purge_due(cat, DAY_7 + timedelta(days=90), "anna")] == ["site.png"]


def test_carrying_out_also_purges_what_is_due(cat, copies, tmp_path):
    kept, copy, done = binned(cat, copies, tmp_path)
    run_due(cat, tmp_path / "data", DAY_7 + timedelta(days=30), "anna")
    assert held(cat) == []


def test_the_admin_sets_how_long_the_bin_keeps_files(cat, copies, tmp_path):
    assert bin_days(cat) == BIN_DAYS == {"copies": 30, "replaced": 90}
    set_bin_days(cat, copies=10, replaced=20)
    assert bin_days(cat) == {"copies": 10, "replaced": 20}
    kept, copy, done = binned(cat, copies, tmp_path)
    assert held(cat)[0].keep_until == DAY_7 + timedelta(days=10)  # what is in the bin follows the setting
    for wrong in ({"copies": 0, "replaced": 20}, {"copies": 10, "replaced": 3651}):
        with pytest.raises(ValueError, match="between 1 and 3650 days"):
            set_bin_days(cat, **wrong)
    assert bin_days(cat) == {"copies": 10, "replaced": 20}


def test_the_space_the_bin_holds_is_ffdrives_own_data(cat, copies, samples, tmp_path):  # 9.4
    kept, copy, done = binned(cat, copies, tmp_path)
    assert held_bytes(cat) == samples.pdf.stat().st_size
    before = savings_report(cat, tmp_path / "data").own_data_bytes
    restore(cat, [done.id], "anna", DAY_7)
    assert savings_report(cat, tmp_path / "data").own_data_bytes == before - samples.pdf.stat().st_size


# --- search follows (Stage 2): the outbox -------------------------------------------------------------------------

def queued(cat, content_id) -> int:
    return cat.connection.execute("SELECT count(*) FROM outbox o JOIN pieces p ON p.id = o.piece_id "
                                  "WHERE p.content_id = %s AND o.op = 'upsert_piece'", (content_id,)).fetchone()[0]


def test_who_may_find_a_file_in_search_follows_clean_up_and_restoring(cat, samples, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    with pikepdf.open(samples.pdf) as pdf:  # the same content, saved again: a content of its own, with pieces
        pdf.docinfo["/ModDate"] = "D:20301231235959"
        pdf.save(home / "Roadmap saved again.pdf")
    add_pdf(cat, home / "Roadmap saved again.pdf")
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    content = cat.find_source_by_sha256(sha256_of(home / "Roadmap saved again.pdf"))
    refresh_proposals(cat, NOW)
    [mark] = Marks(cat).all(("proposed",))
    approve(cat, [mark.id], "anna", NOW)
    first = queued(cat, content)
    run_due(cat, tmp_path / "data", DAY_7, "anna")
    second = queued(cat, content)
    assert second > first  # its last copy in storage went: who may find it is worked out again
    restore(cat, [mark.id], "anna", DAY_7)
    assert queued(cat, content) > second


# --- a run that stopped half-way ---------------------------------------------------------------------------------

def test_a_run_that_stopped_after_moving_a_file_to_the_bin_records_it_the_next_time(cat, copies, tmp_path):
    kept, copy, mark = copies
    Marks(cat).note(mark.id, "started", "anna", {})  # the run before stopped right after moving the file
    bin_file = tmp_path / "data" / "bin" / str(mark.id) / copy.name
    bin_file.parent.mkdir(parents=True)
    os.replace(copy, bin_file)
    [done] = run_due(cat, tmp_path / "data", DAY_7, "anna")
    assert done.status == "done" and done.outcome.startswith("moved to the bin")
    assert [e.bin_path for e in held(cat)] == [bin_file.resolve()]


# --- the command line ---------------------------------------------------------------------------------------------

def test_the_command_line_lists_the_bin_restores_and_sets_how_long_it_keeps_files(db, copies, cat, tmp_path, capsys):
    kept, copy, mark = copies
    data = str(tmp_path / "data")
    cat.connection.execute("UPDATE cleanup_marks SET due_at = now() WHERE id = %s", (mark.id,))
    main(["--data", data, "cleanup", "run"])
    capsys.readouterr()
    assert main(["--data", data, "cleanup", "bin"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("The bin holds 2.6 KB in 1 file. It keeps copies and empty files 30 days")
    assert out[1].startswith(f"#{mark.id} Roadmap (1).pdf, Personal drive, 2.6 KB, kept until ")
    assert main(["--data", data, "cleanup", "settings", "--copies-days", "45"]) == 0
    assert capsys.readouterr().out == ("The bin keeps copies and empty files 45 days, and originals replaced by a "
                                       "smaller version 90 days.\n")
    assert main(["--data", data, "cleanup", "settings", "--replaced-days", "0"]) == 2
    assert "between 1 and 3650 days" in capsys.readouterr().err
    assert main(["--data", data, "cleanup", "restore", str(mark.id)]) == 0
    assert capsys.readouterr().out.startswith(f"#{mark.id} restored: delete")
    assert copy.exists()


# --- scanning again ----------------------------------------------------------------------------------------------

def test_scanning_again_leaves_a_binned_file_in_the_bin_and_its_pointer_unscanned(cat, copies, tmp_path):
    kept, copy, done = binned(cat, copies, tmp_path)
    report = scan_place(cat, copy.parent, name="Personal drive")
    assert (report.files, report.removed) == (0, 0)  # the pointer is ffdrive's, not a file of the place
    assert [r.path for r in Inventory(cat).files(("binned",))] == [copy.resolve()]
    restore(cat, [done.id], "anna", DAY_7)
    assert scan_place(cat, copy.parent, name="Personal drive").files == 1


def test_a_smaller_version_placed_in_storage_is_not_scanned_as_files_and_counts_as_ffdrives_own_data(cat, samples,
                                                                                                      tmp_path):
    team = place_with(tmp_path / "team", samples.video_no_audio, samples.pdf)
    aged(team / "no audio.mp4")
    scan_place(cat, team, name="Team site", kind="shared_site")
    process_recording(team / "no audio.mp4", catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    refresh_proposals(cat, NOW)
    [mark] = [m for m in Marks(cat).all(("proposed",)) if m.path.name == "no audio.mp4"]
    change_mark(cat, mark.id, "downgrade", "A", None, "anna", NOW)
    approve(cat, [mark.id], "anna", NOW)
    run_due(cat, tmp_path / "data", DAY_30, "anna")
    report = scan_place(cat, team, name="Team site")
    assert (report.files, report.new) == (1, 0)  # Roadmap.pdf only: no.ffdrive's files are ffdrive's own
    placed = sum(f.stat().st_size for f in (team / "no audio.ffdrive").rglob("*") if f.is_file())
    own = savings_report(cat, tmp_path / "data")
    assert own.own_data_bytes >= placed + held_bytes(cat)
    restore(cat, [mark.id], "anna", DAY_30)
    assert savings_report(cat, tmp_path / "data").own_data_bytes <= own.own_data_bytes - placed
