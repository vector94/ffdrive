import getpass
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pikepdf
import pymupdf
import pytest
from PIL import Image, ImageDraw

from conftest import place_with
from fakes import speaking
from ffdrive.core.catalogue import Catalogue
from ffdrive.core.db import connect
from ffdrive.cleanup.carry import CleanupRefused, approve, cancel, decline, run_due
from ffdrive.cleanup.groups import proposal_groups
from ffdrive.cleanup.marks import Marks, Proposal
from ffdrive.core.probe import video_size
from ffdrive.cleanup.propose import (MarkRefused, admin_proposal, change_mark, find_proposals, mark_choices,
                                       refresh_proposals, replacement_level)
from ffdrive.cleanup.rules import set_cleanup_rules
from ffdrive.cleanup.stats import StageStats, cleanup_stats
from ffdrive.cli import main
from ffdrive.processing.documents import process_document
from ffdrive.storage.inventory import Inventory
from ffdrive.processing.recordings import process_recording
from ffdrive.core.probe import sha256_of
from ffdrive.storage.scan import scan_place

from cleanup_helpers import (EVERY_SIZE, LONG_AGO, NOW, aged, by_path, pdf_with_picture, photo, picture,
                             rated, video)


# --- proposals ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("forgotten, approved, closed", [
    ("Personal drive", False, "withdrawn"),  # the place of the copy proposed for deletion
    ("Team site", True, "cancelled"),  # the place of the copy kept: never delete the other with no copy known
])
def test_forgetting_a_place_closes_the_open_marks_on_its_files_and_on_copies_kept_there(cat, samples, tmp_path,
                                                                                       forgotten, approved, closed):
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    scan_place(cat, place_with(tmp_path / "home", samples.pdf_copy), name="Personal drive", kind="personal_drive")
    refresh_proposals(cat, NOW)
    [mark] = Marks(cat).all(("proposed",))  # delete the copy in the personal drive, keep the team site's
    if approved:
        approve(cat, [mark.id], "anna", NOW)
    Inventory(cat).forget_place(forgotten)
    assert Marks(cat).all(("proposed", "approved")) == []
    assert [m.status for m in Marks(cat).all()] == [closed]
    assert [entry.detail for entry in Marks(cat).history(mark.id)][-1] == {"reason": f"{forgotten} was forgotten"}
    assert (tmp_path / "home" / samples.pdf_copy.name).exists()  # the files themselves are never touched

def test_copies_not_kept_and_empty_files_are_proposed_for_deletion(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    (home / "empty.txt").touch()
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    found = by_path(find_proposals(cat, NOW))
    copy = found["Roadmap (1).pdf"]
    assert (copy.action, copy.why, copy.keep_path, copy.freed_bytes) == (
        "delete", "copy", (team / "Roadmap.pdf").resolve(), samples.pdf.stat().st_size)
    assert copy.reason == "an exact copy of Roadmap.pdf in Team site"
    assert copy.effects == f"Nothing is lost: {(team / 'Roadmap.pdf').resolve()} stays."
    assert (found["empty.txt"].action, found["empty.txt"].reason, found["empty.txt"].freed_bytes) == (
        "delete", "an empty file", 0)
    assert "Roadmap.pdf" not in found  # the kept copy is never proposed


def test_an_old_recording_is_shrunk_first_and_an_old_document_is_never_replaced_by_its_text(cat, samples, documents,
                                                                                            tmp_path):
    team = place_with(tmp_path / "team", samples.video_no_audio, documents.files[".docx"])
    aged(team / "no audio.mp4", team / "Report.docx")
    scan_place(cat, team, name="Team site", kind="shared_site")
    process_document(team / "Report.docx", catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    found = by_path(find_proposals(cat, NOW))
    shrink = found["no audio.mp4"]
    assert (shrink.action, shrink.level, shrink.target, shrink.why, shrink.freed_estimated) == (
        "downgrade", "C", 480, "unchanged", True)  # a 720p recording can be shrunk before it is processed
    assert shrink.reason == f"not changed since {LONG_AGO:%d %B %Y}"
    assert "Report.docx" not in found  # its text and pictures alone would lose its pages as they are (7.2, 11.3)


@pytest.mark.parametrize("height", [360, 400])  # 360p cannot be shrunk further; 400p to 360p saves only about 19%
def test_an_old_recording_that_cannot_be_shrunk_enough_keeps_only_its_text_and_slides_once_processed(cat, samples,
                                                                                                  tmp_path, height):
    team = tmp_path / "team"
    team.mkdir()
    small = team / "no audio.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(samples.video_no_audio), "-vf", f"scale=-2:{height}",
                    "-c:v", "libx264", str(small)], check=True)
    aged(small)
    scan_place(cat, team, name="Team site", kind="shared_site")
    assert find_proposals(cat, NOW) == []  # not processed yet, so it cannot keep only its text and slides
    recording = process_recording(small, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    [text] = find_proposals(cat, NOW)
    assert (text.level, text.why, text.freed_bytes, text.freed_estimated) == (
        "A", "unchanged", recording.before_bytes - recording.after_bytes, False)
    assert text.effects.startswith("The moving picture and the sound are gone; every sentence and every slide stay")


def test_large_videos_pictures_and_pdfs_are_proposed_one_step_down(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    video(team / "talk.mp4")
    picture(team / "photo.png")
    pdf_with_picture(team / "report.pdf", picture(tmp_path / "inside.png", size=(3840, 2160)))
    scan_place(cat, team, name="Team site", kind="shared_site")
    rated(cat, 0.2)
    found = by_path(find_proposals(cat, NOW, large_bytes=EVERY_SIZE))
    assert {name: (p.level, p.target, p.freed_estimated) for name, p in found.items()} == {
        "talk.mp4": ("C", 720, True), "photo.png": ("C", 1440, True), "report.pdf": ("C", 1440, True)}
    assert found["talk.mp4"].effects == ("The picture is scaled down from 1080p to 720p; the sound, the length and "
                                         "the subtitles stay.")
    assert found["talk.mp4"].reason.endswith(", and of low importance (0.20 of 1)")
    assert all(0 < p.freed_bytes < p.size_bytes for p in found.values())


def test_a_large_file_is_left_alone_when_its_importance_is_high_enough_or_not_known_yet(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    for name in ("low.png", "middle.png", "high.png", "unknown.png"):
        photo(team / name, size=(2000, 1600))
    scan_place(cat, team, name="Team site", kind="shared_site")
    rated(cat, 0.49, "low.png")
    rated(cat, 0.5, "middle.png")
    rated(cat, 1.0, "high.png")
    assert list(by_path(find_proposals(cat, NOW, large_bytes=EVERY_SIZE))) == ["low.png"]


def test_every_copy_of_a_duplicate_stays_in_its_duplicate_group_and_the_kept_one_is_not_downgraded(cat, tmp_path):
    team, home = tmp_path / "team", tmp_path / "home"
    team.mkdir()
    home.mkdir()
    photo(team / "site.png", size=(2000, 1600))
    shutil.copy2(team / "site.png", home / "site (1).png")
    shutil.copy2(team / "site.png", home / "site (2).png")
    photo(team / "other.png", size=(2000, 1600))
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    rated(cat, 0.1)
    found = by_path(find_proposals(cat, NOW, large_bytes=EVERY_SIZE))
    assert {name: (p.action, p.why) for name, p in found.items()} == {
        "site (1).png": ("delete", "copy"), "site (2).png": ("delete", "copy"), "other.png": ("downgrade", "large")}


def test_proposals_are_grouped_duplicates_by_size_then_copies_downgrades_by_size_and_empty_files_apart(cat, tmp_path):
    team, home = tmp_path / "team", tmp_path / "home"
    team.mkdir()
    home.mkdir()
    for name, length, copies in (("small.txt", 2000, 1), ("many.txt", 2000, 2), ("big.txt", 5000, 1)):
        (team / name).write_text(name[0] * length)
        for n in range(1, copies + 1):
            shutil.copy2(team / name, home / f"{Path(name).stem} ({n}).txt")
    photo(team / "wide.png", size=(2400, 1800))
    photo(team / "square.png", size=(1600, 1600))
    aged(team / "wide.png", team / "square.png")
    (team / "b.txt").touch()
    (team / "a.txt").touch()
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    refresh_proposals(cat, NOW, large_bytes=EVERY_SIZE)
    groups = proposal_groups(cat)
    assert [(g.keep_path.name, g.keep_place, g.size_bytes, g.files, g.freed_bytes) for g in groups.duplicates] == [
        ("big.txt", "Team site", 5000, 2, 5000), ("many.txt", "Team site", 2000, 3, 4000),
        ("small.txt", "Team site", 2000, 2, 2000)]
    assert [m.path.name for m in groups.duplicates[1].copies] == ["many (1).txt", "many (2).txt"]
    assert [m.path.name for m in groups.downgrades] == ["wide.png", "square.png"]
    assert groups.downgrades[0].size_bytes > groups.downgrades[1].size_bytes
    assert [m.path.name for m in groups.empty] == ["a.txt", "b.txt"]


def test_small_files_and_files_that_cannot_be_read_are_not_proposed(cat, samples, documents, tmp_path):
    team = place_with(tmp_path / "team", samples.video, documents.broken[".png"], documents.files[".png"])
    scan_place(cat, team, name="Team site", kind="shared_site")
    assert find_proposals(cat, NOW) == []  # with the default sizes, nothing here is large


def test_proposing_again_keeps_marks_withdraws_what_no_longer_applies_and_never_repeats_a_declined_one(cat, samples,
                                                                                                    tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    (home / "empty.txt").touch()
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    assert refresh_proposals(cat, NOW) == (2, 0, 0)
    assert refresh_proposals(cat, NOW) == (0, 2, 0)
    marks = {m.path.name: m for m in Marks(cat).all(("proposed",))}
    decline(cat, [marks["empty.txt"].id], "anna")
    (home / "Roadmap (1).pdf").unlink()
    scan_place(cat, home, name="Personal drive")
    assert refresh_proposals(cat, NOW) == (0, 0, 1)
    assert [m.status for m in Marks(cat).all()] == ["declined", "withdrawn"]


def test_asking_again_later_holds_back_every_proposal_for_the_file_until_the_day(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home")
    (home / "empty.txt").touch()
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    assert refresh_proposals(cat, NOW) == (1, 0, 0)
    [empty_mark] = Marks(cat).all(("proposed",))

    later_day = NOW + timedelta(days=30)
    [declined_mark] = decline(cat, [empty_mark.id], "anna", ask_again_at=later_day)
    assert declined_mark.ask_again_at == later_day

    (home / "empty.txt").write_bytes(b"temporary")
    shutil.copy2(samples.pdf, home / "empty.txt")
    scan_place(cat, home, name="Personal drive")

    assert refresh_proposals(cat, NOW + timedelta(days=29)) == (0, 0, 0)
    assert Marks(cat).all(("proposed",)) == []

    assert refresh_proposals(cat, NOW + timedelta(days=31)).added == 1


def test_a_decline_without_ask_again_still_holds_back_only_the_same_thing_for_the_same_content(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home")
    (home / "empty.txt").touch()
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    assert refresh_proposals(cat, NOW) == (1, 0, 0)
    [empty_mark] = Marks(cat).all(("proposed",))

    [declined_mark] = decline(cat, [empty_mark.id], "anna")
    assert declined_mark.ask_again_at is None
    assert refresh_proposals(cat, NOW + timedelta(days=365)) == (0, 0, 0)

    shutil.copy2(samples.pdf, home / "empty.txt")
    scan_place(cat, home, name="Personal drive")
    assert refresh_proposals(cat, NOW).added == 1


def test_a_large_old_pdf_nobody_opens_is_proposed_for_shrinking_until_people_open_it(cat, tmp_path):
    from ffdrive.storage.importance import import_access_log

    pic = photo(tmp_path / "pic.png", size=(2000, 1600))
    team = tmp_path / "team"
    team.mkdir()
    pdf = pdf_with_picture(team / "Report.pdf", pic)
    set_cleanup_rules(cat, large_bytes={"pdf": 1})
    aged(pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    refresh_proposals(cat, NOW)

    [mark] = Marks(cat).all(("proposed",))
    assert mark.why == "large"
    assert "of low importance" in mark.reason

    scanned_path = str(pdf.resolve())
    lines = ["path,time\n"] + [
        f"{scanned_path},{(NOW - timedelta(days=1) + timedelta(hours=h)).isoformat()}\n" for h in range(6)
    ]
    import_access_log(cat, lines)
    refresh_proposals(cat, NOW)
    assert Marks(cat).get(mark.id).status == "withdrawn"


def test_an_unattended_refresh_proposes_a_sub_clip_but_never_approves_it(cat, samples, tmp_path, monkeypatch):
    team = place_with(tmp_path / "team", samples.pdf, samples.pdf_copy)
    scan_place(cat, team, name="Team site", kind="shared_site")
    files = Inventory(cat).files(("active",))
    keep_row = next(r for r in files if r.path.name == "Roadmap.pdf")
    copy_row = next(r for r in files if r.path.name == "Roadmap (1).pdf")
    fake_subclip = Proposal(
        copy_row.id,
        copy_row.path,
        copy_row.place_name,
        copy_row.sha256,
        copy_row.size_bytes,
        "delete",
        None,
        None,
        keep_row.id,
        keep_row.path,
        "subclip",
        "verified sub-clip contained in parent",
        f"Nothing is lost: {keep_row.path} stays.",
        copy_row.size_bytes,
        False,
    )
    monkeypatch.setattr("ffdrive.cleanup.propose.find_proposals", lambda *args, **kwargs: [fake_subclip])

    refresh_proposals(cat, NOW, unattended=True)
    [mark] = Marks(cat).all()
    assert mark.status == "proposed"
    assert mark.approved_by is None

    refresh_proposals(cat, NOW)
    [mark] = Marks(cat).all()
    assert mark.status == "approved"
    assert mark.approved_by == "ffdrive"


# --- the admin's own marks ----------------------------------------------------------------------------

def test_the_only_copy_is_never_proposed_and_can_never_be_marked_for_deletion(cat, samples, tmp_path):  # N1.1
    team = place_with(tmp_path / "team", samples.pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    assert find_proposals(cat, NOW) == []
    with pytest.raises(MarkRefused, match="^it is the only copy of its content: ffdrive never deletes it$"):
        admin_proposal(cat, team / "Roadmap.pdf", "delete", None, None, NOW)
    assert Marks(cat).all() == []


def test_a_mark_that_would_delete_the_only_copy_is_never_approved_nor_carried_out(cat, samples, tmp_path):  # N1.1
    team = place_with(tmp_path / "team", samples.pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    [row] = Inventory(cat).files(("active",))
    old = Marks(cat).add(Proposal(row.id, row.path, row.place_name, row.sha256, row.size_bytes, "delete", None, None,
                                  None, None, "admin", "made before the rule", "gone", row.size_bytes, False), "anna")
    with pytest.raises(CleanupRefused, match=f"^mark {old.id} would delete the only copy of Roadmap.pdf: ffdrive never "
                                             "deletes the only copy$"):
        approve(cat, [old.id], "anna", NOW)
    cat.connection.execute("UPDATE cleanup_marks SET status = 'approved', due_at = %s WHERE id = %s", (NOW, old.id))
    [failed] = run_due(cat, tmp_path / "data", NOW, "anna")
    assert (failed.status, failed.outcome) == ("failed", "it is the only copy of its content: ffdrive never deletes it")
    assert (team / "Roadmap.pdf").exists()


def test_the_admin_may_mark_the_kept_copy_and_the_other_one_is_kept_instead(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    proposal = admin_proposal(cat, team / "Roadmap.pdf", "delete", None, None, NOW)
    assert (proposal.why, proposal.keep_path) == ("admin", (home / "Roadmap (1).pdf").resolve())


def test_the_last_copy_not_marked_cannot_be_marked_and_a_file_with_an_open_mark_cannot_be_marked(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    refresh_proposals(cat, NOW)  # Roadmap (1).pdf is proposed for deletion
    [mark] = Marks(cat).all()
    with pytest.raises(MarkRefused, match="^every other copy is already marked for deletion, so it is the last one: "
                                          "ffdrive never deletes it$"):
        admin_proposal(cat, team / "Roadmap.pdf", "delete", None, None, NOW)
    with pytest.raises(MarkRefused, match=f"already has a mark that is not finished: #{mark.id}"):
        admin_proposal(cat, home / "Roadmap (1).pdf", "delete", None, None, NOW)


def test_a_copy_whose_kept_copy_the_admin_marked_for_deletion_is_not_proposed(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    Marks(cat).add(admin_proposal(cat, team / "Roadmap.pdf", "delete", None, None, NOW), "anna")
    assert refresh_proposals(cat, NOW) == (0, 0, 0)


@pytest.mark.parametrize("name, level, target, refusal", [
    ("audio only.m4a", "C", None, "only sound"),
    ("Kick off.mp4", "A", None, "processed first"),
    ("Kick off.mp4", "B", None, "processed first"),
    ("Kick off.mp4", "C", 1080, "720p already"),
    ("Roadmap.pdf", "C", 720, "no picture in it is larger"),
    ("Roadmap.pdf", "A", None, "only a recording can be changed to keep only the text and slides"),
    ("Roadmap.pdf", "A'", None, "no downgrade called A'")])
def test_a_downgrade_a_file_cannot_take_is_refused(cat, samples, tmp_path, name, level, target, refusal):
    team = place_with(tmp_path / "team", samples.audio_only, samples.video, samples.pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    with pytest.raises(MarkRefused, match=refusal):
        admin_proposal(cat, team / name, "downgrade", level, target, NOW)


def test_a_file_that_cannot_be_read_is_never_marked(cat, locked_pdf, tmp_path):
    team = place_with(tmp_path / "team", locked_pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    with pytest.raises(MarkRefused, match="cannot be read"):
        admin_proposal(cat, team / locked_pdf.name, "delete", None, None, NOW)


# --- the admin changing a proposal --------------------------------------------------------------------

def test_the_admin_changes_a_shrink_to_a_smaller_size_but_never_to_deleting_the_only_copy(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    photo(team / "site.png", size=(2000, 1600))
    aged(team / "site.png")
    scan_place(cat, team, name="Team site", kind="shared_site")
    refresh_proposals(cat, NOW, large_bytes=EVERY_SIZE)
    [mark] = Marks(cat).all(("proposed",))
    assert mark.what == "shrink to 1440p"
    _, found = mark_choices(cat, mark.id)
    assert [(p.action, p.level, p.target) for p in found] == [
        ("downgrade", "C", step) for step in (1440, 1080, 720, 480, 360)]  # never delete: it is the only copy (N1.1)

    smaller = change_mark(cat, mark.id, "downgrade", "C", 360, "anna", NOW)
    assert (smaller.what, smaller.status, smaller.changed_by, smaller.changed_at) == (
        "shrink to 360p", "proposed", "anna", NOW)
    assert smaller.reason == mark.reason and smaller.freed_bytes > mark.freed_bytes
    assert smaller.effects.startswith("The picture is scaled down from 1600p to 360p")
    assert refresh_proposals(cat, NOW, large_bytes=EVERY_SIZE) == (0, 0, 0)  # changed by the admin, so left alone
    assert Marks(cat).get(mark.id).target == 360

    with pytest.raises(MarkRefused, match="^site.png cannot be changed to delete; it can be changed to shrink to 1440p"):
        change_mark(cat, mark.id, "delete", None, None, "anna", NOW)
    assert [(e.event, e.detail) for e in Marks(cat).history(mark.id)][1:] == [
        ("changed", {"from": "shrink to 1440p", "to": "shrink to 360p"})]
    assert [m.path.name for m in proposal_groups(cat).downgrades] == ["site.png"]


def test_a_copy_changed_to_shrink_stays_in_its_duplicate_group_and_can_go_back_to_delete(cat, tmp_path):
    team, home = tmp_path / "team", tmp_path / "home"
    team.mkdir()
    home.mkdir()
    photo(team / "site.png", size=(2000, 1600))
    shutil.copy2(team / "site.png", home / "site (1).png")
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    refresh_proposals(cat, NOW)
    [mark] = Marks(cat).all(("proposed",))
    shrunk = change_mark(cat, mark.id, "downgrade", "C", None, "anna", NOW)  # no size given: one size smaller
    assert (shrunk.what, shrunk.keep_path) == ("shrink to 1440p", (team / "site.png").resolve())
    [group] = proposal_groups(cat).duplicates
    assert [(m.path.name, m.action) for m in group.copies] == [("site (1).png", "downgrade")]
    back = change_mark(cat, mark.id, "delete", None, None, "anna", NOW)
    assert back.effects == f"Nothing is lost: {(team / 'site.png').resolve()} stays."


def test_a_change_the_file_cannot_take_or_to_a_mark_that_is_not_proposed_is_refused(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    refresh_proposals(cat, NOW)
    [mark] = Marks(cat).all(("proposed",))
    with pytest.raises(MarkRefused, match=r"^Roadmap \(1\)\.pdf cannot be changed to shrink to 720p; it can be "
                                          r"changed to delete$"):
        change_mark(cat, mark.id, "downgrade", "C", 720, "anna", NOW)
    approve(cat, [mark.id], "anna", NOW)
    with pytest.raises(MarkRefused, match="is approved; only a proposed mark can be changed"):
        change_mark(cat, mark.id, "delete", None, None, "anna", NOW)
    with pytest.raises(KeyError):
        mark_choices(cat, mark.id + 1000)


# --- approving, declining, cancelling -----------------------------------------------------------------

@pytest.fixture
def proposed(cat, samples, tmp_path):
    """A proposal to delete a copy and a proposal to downgrade, keyed by action."""
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    video(home / "talk.mp4", size="1280x720", seconds=2)
    aged(home / "talk.mp4")
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    refresh_proposals(cat, NOW, large_bytes=EVERY_SIZE)
    return {m.action: m for m in Marks(cat).all(("proposed",))}


def test_approving_sets_the_day_seven_days_for_a_deletion_and_thirty_for_a_downgrade(cat, proposed):
    approved = approve(cat, [proposed["delete"].id, proposed["downgrade"].id], "anna", NOW)
    assert [(m.status, m.due_at, m.approved_by) for m in approved] == [
        ("approved", NOW + timedelta(days=7), "anna"), ("approved", NOW + timedelta(days=30), "anna")]
    assert [e.event for e in Marks(cat).history(proposed["delete"].id)] == ["proposed", "approved"]


def test_the_admin_can_choose_the_day(cat, proposed):
    [mark] = approve(cat, [proposed["delete"].id], "anna", NOW, due_at=datetime(2026, 12, 1, tzinfo=UTC))
    assert mark.due_at == datetime(2026, 12, 1, tzinfo=UTC)


def test_approval_is_all_or_nothing_and_only_for_proposed_marks(cat, proposed):
    approve(cat, [proposed["delete"].id], "anna", NOW)
    with pytest.raises(CleanupRefused, match="is approved"):
        approve(cat, [proposed["downgrade"].id, proposed["delete"].id], "anna", NOW)
    assert Marks(cat).get(proposed["downgrade"].id).status == "proposed"


def test_an_approved_mark_can_be_cancelled_before_its_day(cat, proposed, tmp_path):
    approve(cat, [proposed["delete"].id], "anna", NOW)
    [mark] = cancel(cat, [proposed["delete"].id], "anna", NOW)
    assert mark.status == "cancelled"
    assert run_due(cat, tmp_path / "data", NOW + timedelta(days=60), "anna") == []
    assert (tmp_path / "home" / "Roadmap (1).pdf").exists()


# --- carrying out -------------------------------------------------------------------------------------

def test_nothing_is_carried_out_before_its_day(cat, proposed, tmp_path):
    approve(cat, [proposed["delete"].id], "anna", NOW)
    assert run_due(cat, tmp_path / "data", NOW + timedelta(days=6), "anna") == []
    assert (tmp_path / "home" / "Roadmap (1).pdf").exists()


def test_a_copy_is_deleted_on_its_day_and_the_kept_one_stays(cat, proposed, samples, tmp_path):
    approve(cat, [proposed["delete"].id], "anna", NOW)
    [mark] = run_due(cat, tmp_path / "data", NOW + timedelta(days=7), "anna")
    assert (mark.status, mark.outcome) == ("done", "moved to the bin; Roadmap (1).pdf.ffdrive.html points to "
                                                   f"{(tmp_path / 'team' / 'Roadmap.pdf').resolve()}")
    assert not (tmp_path / "home" / "Roadmap (1).pdf").exists() and (tmp_path / "team" / "Roadmap.pdf").exists()
    [row] = [r for r in Inventory(cat).files(("binned",))]
    assert (row.path.name, row.note) == ("Roadmap (1).pdf", "moved to the bin in clean-up")
    history = Marks(cat).history(mark.id)
    assert [e.event for e in history] == ["proposed", "approved", "started", "done"]
    assert history[-1].detail["freed_bytes"] == samples.pdf.stat().st_size and history[-1].by_whom == "anna"


@pytest.mark.parametrize("change", ["title", "gone"])
def test_a_copy_whose_kept_copy_changed_or_went_is_not_deleted(cat, proposed, tmp_path, change):
    approve(cat, [proposed["delete"].id], "anna", NOW)
    kept = (tmp_path / "team" / "Roadmap.pdf").resolve()
    if change == "gone":
        kept.unlink()
    else:
        with pikepdf.open(kept, allow_overwriting_input=True) as pdf:
            pdf.docinfo["/Title"] = "Roadmap, revised"
            pdf.save(kept)
    [mark] = run_due(cat, tmp_path / "data", NOW + timedelta(days=7), "anna")
    expected = (f"the copy to keep is gone: {kept}" if change == "gone"
                else f"the copy to keep no longer has the same content: {kept}")
    assert (mark.status, mark.outcome) == ("failed", expected)
    assert (tmp_path / "home" / "Roadmap (1).pdf").exists()


def test_bytes_added_after_the_end_of_a_kept_pdf_leave_its_content_the_same(cat, proposed, tmp_path):
    approve(cat, [proposed["delete"].id], "anna", NOW)
    kept = tmp_path / "team" / "Roadmap.pdf"
    kept.write_bytes(kept.read_bytes() + b"% a comment after the end\n")
    assert run_due(cat, tmp_path / "data", NOW + timedelta(days=7), "anna")[0].status == "done"


def test_a_file_changed_since_it_was_marked_is_left_alone(cat, proposed, tmp_path):
    approve(cat, [proposed["delete"].id], "anna", NOW)
    copy = tmp_path / "home" / "Roadmap (1).pdf"
    copy.write_bytes(copy.read_bytes() + b"% edited\n")
    [mark] = run_due(cat, tmp_path / "data", NOW + timedelta(days=7), "anna")
    assert (mark.status, mark.outcome) == ("failed", "the file changed since it was marked") and copy.exists()


def test_a_copy_with_the_same_content_but_new_dates_is_deleted_too(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = tmp_path / "home"
    home.mkdir()
    saved_again = home / "Roadmap saved again.pdf"
    with pymupdf.open(samples.pdf) as doc:
        doc.set_metadata({"modDate": "D:20301231235959"})
        doc.save(saved_again)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    refresh_proposals(cat, NOW)
    [proposal] = Marks(cat).all(("proposed",))
    assert proposal.reason.startswith("an exact copy of Roadmap.pdf in Team site; the same content, only ModDate")
    approve(cat, [proposal.id], "anna", NOW)
    assert run_due(cat, tmp_path / "data", NOW + timedelta(days=7), "anna")[0].status == "done"
    assert not saved_again.exists()


def test_an_empty_file_is_deleted(cat, tmp_path):
    team = place_with(tmp_path / "team")
    (team / "empty.txt").touch()
    scan_place(cat, team, name="Team site", kind="shared_site")
    refresh_proposals(cat, NOW)
    approve(cat, [Marks(cat).all()[0].id], "anna", NOW)
    assert run_due(cat, tmp_path / "data", NOW + timedelta(days=7), "anna")[0].outcome == "moved to the bin"
    assert not (team / "empty.txt").exists()


def test_keeping_only_the_text_puts_the_package_in_the_files_place_and_deletes_the_file(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.video_no_audio)
    aged(team / "no audio.mp4")
    scan_place(cat, team, name="Team site", kind="shared_site")
    data, out = tmp_path / "data", tmp_path / "out"
    process_recording(team / "no audio.mp4", catalogue=cat, data_dir=data, out_dir=out)
    refresh_proposals(cat, NOW)
    [mark] = Marks(cat).all(("proposed",))
    change_mark(cat, mark.id, "downgrade", "A", None, "anna", NOW)  # proposed shrinking; the admin keeps only the text
    approve(cat, [mark.id], "anna", NOW)
    [done] = run_due(cat, data, NOW + timedelta(days=30), "anna")
    assert done.outcome == "replaced by no audio.ffdrive; the recording is in the bin"
    assert sorted(p.name for p in team.iterdir() if not p.name.startswith(".")) == ["no audio.ffdrive"]
    assert {"figures", "manifest.json", "slides", "thumbnails"} <= {p.name for p in (team / "no audio.ffdrive").iterdir()}


def test_a_recording_whose_smaller_version_keeps_its_sound_is_replaced_at_level_b(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.video)
    aged(team / "Kick off.mp4")
    scan_place(cat, team, name="Team site", kind="shared_site")
    process_recording(team / "Kick off.mp4", catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                      engines=speaking(), level="B")
    refresh_proposals(cat, NOW)
    [mark] = Marks(cat).all(("proposed",))
    _, found = mark_choices(cat, mark.id)
    replace = [p for p in found if p.level in ("A", "B")]
    assert [p.level for p in replace] == ["B"]  # the level its smaller version keeps; not A, which needs processing again
    assert replace[0].effects.startswith("The moving picture is gone; every sentence, every slide and the speech as "
                                         "sound stay")
    with pytest.raises(MarkRefused, match="cannot be changed to keep only the text and slides; it can be changed to "
                                          "keep only the text, the slides and the sound"):
        change_mark(cat, mark.id, "downgrade", "A", None, "anna", NOW)
    assert replacement_level(cat, team / "Kick off.mp4") == "B"  # what the command line's --keep-text asks for
    assert change_mark(cat, mark.id, "downgrade", "B", None, "anna", NOW).what == (
        "keep only the text, the slides and the sound")


def test_level_c_makes_a_video_a_picture_and_a_pdf_smaller_in_their_place(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    talk = video(team / "talk.mp4")
    snapshot = photo(team / "photo.png")
    report = pdf_with_picture(team / "report.pdf", picture(tmp_path / "inside.png", size=(3840, 2160)))
    before = {path.name: path.stat().st_size for path in (talk, snapshot, report)}
    aged(talk, snapshot, report)
    scan_place(cat, team, name="Team site", kind="shared_site")
    refresh_proposals(cat, NOW, large_bytes=EVERY_SIZE)
    approve(cat, [m.id for m in Marks(cat).all(("proposed",))], "anna", NOW)
    done = run_due(cat, tmp_path / "data", NOW + timedelta(days=30), "anna")
    assert [m.status for m in done] == ["done", "done", "done"], [m.outcome for m in done]
    assert all(path.stat().st_size < before[path.name] for path in (talk, snapshot, report))
    assert (video_size(talk).height, round(video_size(talk).duration_s), video_size(talk).audio_streams) == (720, 4, 1)
    assert min(Image.open(snapshot).size) == 1440
    with pymupdf.open(report) as doc:
        assert doc[0].get_text().strip() == "Results of the pilot"
        assert {min(w, h) for _, _, w, h, *_ in doc[0].get_images(full=True)} == {1440}
    assert not (tmp_path / "data" / "work" / "cleanup").exists() or not any((tmp_path / "data" / "work" / "cleanup").iterdir())


def test_a_smaller_version_that_is_not_smaller_leaves_the_file_as_it_was(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    photo = picture(team / "photo.jpg", size=(3000, 2000), quality=5)
    before = photo.read_bytes()
    aged(photo)
    scan_place(cat, team, name="Team site", kind="shared_site")
    refresh_proposals(cat, NOW, large_bytes=EVERY_SIZE)
    approve(cat, [m.id for m in Marks(cat).all(("proposed",))], "anna", NOW)
    [mark] = run_due(cat, tmp_path / "data", NOW + timedelta(days=30), "anna")
    assert (mark.status, mark.outcome.split(" (")[0]) == ("failed", "the 1440p version is not smaller")
    assert photo.read_bytes() == before


def test_a_run_that_stopped_after_deleting_is_recorded_as_done(cat, proposed, tmp_path):
    approve(cat, [proposed["delete"].id], "anna", NOW)
    Marks(cat).note(proposed["delete"].id, "started", "anna", {})  # the run before stopped right after deleting
    (tmp_path / "home" / "Roadmap (1).pdf").unlink()
    [mark] = run_due(cat, tmp_path / "data", NOW + timedelta(days=7), "anna")
    assert (mark.status, mark.outcome) == ("done", "it was already gone: the run before stopped before recording it")


def test_only_one_run_at_a_time(cat, db, proposed, tmp_path):
    other = Catalogue.connect(db)
    try:
        assert Marks(other).take_run_lock()
        with pytest.raises(CleanupRefused, match="already going on"):
            run_due(cat, tmp_path / "data", NOW, "anna")
    finally:
        other.close()


# --- the command line ---------------------------------------------------------------------------------

def test_the_command_line_proposes_then_needs_each_id_to_approve_and_carries_out_what_is_due(db, samples, tmp_path,
                                                                                              capsys):
    data = str(tmp_path / "data")
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    main(["--data", data, "scan", str(team), "--name", "Team site", "--kind", "shared_site"])
    main(["--data", data, "scan", str(home), "--name", "Personal drive", "--kind", "personal_drive"])
    capsys.readouterr()
    assert main(["--data", data, "cleanup", "propose"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "0 new, 1 still standing, 0 withdrawn"
    mark_id = out[1].split()[0].lstrip("#")
    assert out[1] == f"#{mark_id} proposed: delete, frees {samples.pdf.stat().st_size / 1000:.1f} KB"
    with pytest.raises(SystemExit):
        main(["--data", data, "cleanup", "approve"])  # every id has to be given
    assert main(["--data", data, "cleanup", "approve", mark_id, "--on", "2000-01-01"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == f"#{mark_id} approved, on 01 Jan 2000: delete, frees 2.6 KB"
    with connect(db) as conn:  # no one signs in on the command line: it records the computer's user
        approver = conn.execute("SELECT approved_by FROM cleanup_marks WHERE id = %s", (int(mark_id),)).fetchone()
    assert approver == (getpass.getuser(),)
    assert main(["--data", data, "cleanup", "run"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == f"#{mark_id} done: delete, frees 2.6 KB"
    assert not (home / "Roadmap (1).pdf").exists()
    assert main(["--data", data, "cleanup", "approve", mark_id]) == 2
    assert capsys.readouterr().err == f"refused: mark {mark_id} is done; only a proposed mark can be approved\n"


def test_the_command_line_marks_a_file_itself(db, samples, tmp_path, capsys):
    data = str(tmp_path / "data")
    team = place_with(tmp_path / "team", samples.pdf, samples.video)
    main(["--data", data, "scan", str(team), "--name", "Team site"])
    capsys.readouterr()
    assert main(["--data", data, "cleanup", "mark", str(team / "Roadmap.pdf"), "--delete"]) == 2
    assert capsys.readouterr().err == "refused: it is the only copy of its content: ffdrive never deletes it\n"
    assert main(["--data", data, "cleanup", "mark", str(tmp_path / "elsewhere.pdf"), "--delete"]) == 2
    assert capsys.readouterr().err == f"refused: {(tmp_path / 'elsewhere.pdf').resolve()} is not a file found in a " \
                                      "scanned place\n"
    assert main(["--data", data, "cleanup", "mark", str(team / "Kick off.mp4"), "--shrink", "360"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].endswith("proposed: shrink to 360p, frees about " + out[0].split("about ")[1])
    assert out[2] == "  why: marked by the admin"
    assert main(["--data", data, "cleanup", "mark", str(team / "Kick off.mp4"), "--keep-text"]) == 2
    assert capsys.readouterr().err.startswith("refused: it already has a mark that is not finished")


def test_the_command_line_lists_what_a_proposal_can_become_and_changes_it(db, tmp_path, capsys):
    data = str(tmp_path / "data")
    team = tmp_path / "team"
    team.mkdir()
    photo(team / "site.png", size=(2000, 1600))
    main(["--data", data, "scan", str(team), "--name", "Team site"])
    main(["--data", data, "cleanup", "mark", str(team / "site.png"), "--shrink"])
    mark_id = capsys.readouterr().out.splitlines()[-4].split()[0].lstrip("#")
    assert main(["--data", data, "cleanup", "choices", mark_id]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"#{mark_id} site.png can be changed to:"
    assert [line.split(",")[0].strip() for line in out[1::2]] == [
        "shrink to 1440p (now)", "shrink to 1080p", "shrink to 720p", "shrink to 480p", "shrink to 360p"]
    assert not any("WARNING" in line for line in out)
    assert main(["--data", data, "cleanup", "change", mark_id, "--shrink", "720"]) == 0
    assert capsys.readouterr().out.startswith(f"#{mark_id} proposed: shrink to 720p, frees about ")
    assert main(["--data", data, "cleanup", "change", mark_id, "--keep-text"]) == 2
    assert capsys.readouterr().err == (
        "refused: site.png cannot be changed to keep only the text and slides; it can be changed to "
        "shrink to 1440p, shrink to 1080p, shrink to 720p, shrink to 480p, shrink to 360p\n")


def test_stats_count_estimated_storage_freed_across_files_before_and_after_carrying_out(cat, proposed, samples, tmp_path):
    pdf_bytes = samples.pdf.stat().st_size
    talk_path = tmp_path / "home" / "talk.mp4"
    talk_before = talk_path.stat().st_size
    total_before = pdf_bytes * 2 + talk_before

    # One proposed deletion + one approved Level B downgrade waiting for its day
    approve(cat, [proposed["downgrade"].id], "anna", NOW)
    stats = cleanup_stats(cat)
    est_talk_freed = proposed["downgrade"].freed_bytes
    assert (stats.scanned_files, stats.before_bytes, stats.files, stats.freed_bytes, stats.freed_estimated) == (
        3, total_before, 2, pdf_bytes + est_talk_freed, True)
    assert stats.after_bytes == total_before - (pdf_bytes + est_talk_freed)
    assert stats.proposed == StageStats(1, pdf_bytes, False)
    assert stats.approved == StageStats(1, est_talk_freed, True)
    assert stats.done == StageStats(0, 0, False)

    # Carry out the Level B downgrade: exact bytes freed replace the estimate, even before rescanning
    [done_b] = run_due(cat, tmp_path / "data", NOW + timedelta(days=30), "anna")
    actual_talk_freed = talk_before - talk_path.stat().st_size
    assert (done_b.status, done_b.freed_bytes, done_b.freed_estimated) == ("done", actual_talk_freed, False)

    after_b = cleanup_stats(cat)
    assert (after_b.before_bytes, after_b.files, after_b.freed_bytes, after_b.freed_estimated) == (
        total_before - actual_talk_freed, 1, pdf_bytes, False)
    assert after_b.done == StageStats(1, actual_talk_freed, False)

    # Rescanning keeps the same current storage total
    scan_place(cat, tmp_path / "home", name="Personal drive")
    assert cleanup_stats(cat).before_bytes == after_b.before_bytes


def test_the_command_line_reports_cleanup_stats(db, samples, tmp_path, capsys):
    data = str(tmp_path / "data")
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    main(["--data", data, "scan", str(team), "--name", "Team site", "--kind", "shared_site"])
    main(["--data", data, "scan", str(home), "--name", "Personal drive", "--kind", "personal_drive"])
    main(["--data", data, "cleanup", "propose"])
    propose_lines = capsys.readouterr().out.splitlines()
    assert propose_lines[-1].startswith("Estimated storage freed: 2.6 KB across 1 file (50.0% of 5.3 KB;")

    assert main(["--data", data, "cleanup", "stats"]) == 0
    stats_lines = capsys.readouterr().out.splitlines()
    assert stats_lines == [
        "Estimated storage freed: 2.6 KB across 1 file (50.0% of 5.3 KB; 2.6 KB left after clean-up)",
        "  proposed: 1 file, 2.6 KB",
        "  approved, waiting for their day: 0 files, 0.0 B",
        "  carried out: 0 files, 0.0 B",
    ]
