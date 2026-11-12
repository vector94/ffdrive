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
from slimstore.catalogue import Catalogue
from slimstore.cleanup.carry import CleanupRefused, approve, cancel, decline, run_due
from slimstore.cleanup.marks import Marks
from slimstore.cleanup.media import video_size
from slimstore.cleanup.propose import MarkRefused, admin_proposal, find_proposals, refresh_proposals
from slimstore.cleanup.stats import StageStats, cleanup_stats
from slimstore.cli import main
from slimstore.documents import process_document
from slimstore.inventory import Inventory
from slimstore.pipeline import process_recording
from slimstore.probe import sha256_of
from slimstore.scan import scan_place

NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
LONG_AGO = NOW - timedelta(days=400)
EVERY_SIZE = {"recording": 1, "image": 1, "pdf": 1}  # 每个录像、图片和 PDF 都算大文件


def aged(*paths: Path) -> None:
    """让文件看起来 400 天没有改过。"""
    for path in paths:
        os.utime(path, (LONG_AGO.timestamp(), LONG_AGO.timestamp()))


def by_path(proposals) -> dict[str, object]:
    return {p.path.name: p for p in proposals}


def video(path: Path, size: str = "1920x1080", seconds: int = 4) -> Path:
    """一段画面一直在动、带声音的录像，用高画质编码，缩小以后一定变小。"""
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", str(seconds), "-c:v", "libx264", "-crf", "16",
                    "-c:a", "aac", "-shortest", str(path)], check=True)
    return path


def picture(path: Path, size=(4000, 3000), **options) -> Path:
    """线条组成的图：缩小以后的 PNG 反而可能更大。"""
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    for x in range(0, size[0], 50):
        draw.line([(x, 0), (size[0] - x, size[1])], fill=(x % 256, 80, 160), width=3)
    image.save(path, **options)
    return path


def photo(path: Path, size=(4000, 3000)) -> Path:
    """像照片一样有噪点的图：缩小以后一定变小。"""
    noise = Image.effect_noise(size, 60)
    Image.merge("RGB", (noise, Image.linear_gradient("L").resize(size), noise.transpose(Image.Transpose.FLIP_LEFT_RIGHT))
                ).save(path)
    return path


def pdf_with_picture(path: Path, picture_path: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    page.insert_text((40, 40), "Results of the pilot", fontsize=20)
    page.insert_image(pymupdf.Rect(40, 60, 800, 560), filename=str(picture_path))
    doc.save(path)
    doc.close()
    return path


# --- 提议 ---------------------------------------------------------------------------------------------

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


def test_old_processed_recordings_and_documents_are_proposed_for_level_a_and_a_prime(cat, samples, documents, tmp_path):
    team = place_with(tmp_path / "team", samples.video_no_audio, documents.files[".docx"])
    aged(team / "no audio.mp4", team / "Report.docx")
    scan_place(cat, team, name="Team site", kind="shared_site")
    data, out = tmp_path / "data", tmp_path / "out"
    recording = process_recording(team / "no audio.mp4", catalogue=cat, data_dir=data, out_dir=out)
    document = process_document(team / "Report.docx", catalogue=cat, data_dir=data, out_dir=out)
    found = by_path(find_proposals(cat, NOW))
    a, a_prime = found["no audio.mp4"], found["Report.docx"]
    assert (a.action, a.level, a.why, a.freed_bytes, a.freed_estimated) == (
        "downgrade", "A", "unchanged", recording.before_bytes - recording.after_bytes, False)
    assert a.reason == f"not changed since {LONG_AGO:%d %B %Y}"
    assert a.effects.startswith("The moving picture and the sound are gone; every sentence and every slide stay")
    assert (a_prime.level, a_prime.freed_bytes) == ("A'", document.package.before_bytes - document.package.after_bytes)
    assert a_prime.effects.startswith("Styles, layout and fonts are gone")


def test_an_old_recording_without_a_package_is_not_proposed_for_level_a(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.video_no_audio)
    aged(team / "no audio.mp4")
    scan_place(cat, team, name="Team site", kind="shared_site")
    assert find_proposals(cat, NOW) == []


def test_large_videos_pictures_and_pdfs_are_proposed_one_step_down(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    video(team / "talk.mp4")
    picture(team / "photo.png")
    pdf_with_picture(team / "report.pdf", picture(tmp_path / "inside.png", size=(3840, 2160)))
    scan_place(cat, team, name="Team site", kind="shared_site")
    found = by_path(find_proposals(cat, NOW, large_bytes=EVERY_SIZE))
    assert {name: (p.level, p.target, p.freed_estimated) for name, p in found.items()} == {
        "talk.mp4": ("B", 720, True), "photo.png": ("B", 1440, True), "report.pdf": ("B", 1440, True)}
    assert found["talk.mp4"].effects == ("The picture is scaled down from 1080p to 720p; the sound, the length and "
                                         "the subtitles stay.")
    assert all(0 < p.freed_bytes < p.size_bytes for p in found.values())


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


# --- 管理员自己的标记 -------------------------------------------------------------------------------------

def test_the_only_copy_is_never_marked_for_deletion(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    with pytest.raises(MarkRefused, match="only copy of its content"):
        admin_proposal(cat, team / "Roadmap.pdf", "delete", None, None, NOW)


def test_the_admin_may_mark_the_kept_copy_and_the_other_one_is_kept_instead(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    proposal = admin_proposal(cat, team / "Roadmap.pdf", "delete", None, None, NOW)
    assert (proposal.why, proposal.keep_path) == ("admin", (home / "Roadmap (1).pdf").resolve())


def test_the_last_copy_not_marked_and_a_file_with_an_open_mark_cannot_be_marked(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    refresh_proposals(cat, NOW)  # Roadmap (1).pdf is proposed for deletion
    [mark] = Marks(cat).all()
    with pytest.raises(MarkRefused, match="every other copy is already marked for deletion"):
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
    ("audio only.m4a", "B", None, "only sound"),
    ("Kick off.mp4", "A", None, "processed first"),
    ("Kick off.mp4", "A'", None, "for documents"),
    ("Kick off.mp4", "B", 1080, "720p already"),
    ("Roadmap.pdf", "B", 720, "no picture in it is larger"),
    ("Roadmap.pdf", "C", None, "no level C")])
def test_a_level_a_file_cannot_take_is_refused(cat, samples, tmp_path, name, level, target, refusal):
    team = place_with(tmp_path / "team", samples.audio_only, samples.video, samples.pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    with pytest.raises(MarkRefused, match=refusal):
        admin_proposal(cat, team / name, "downgrade", level, target, NOW)


def test_a_file_that_cannot_be_read_is_never_marked(cat, locked_pdf, tmp_path):
    team = place_with(tmp_path / "team", locked_pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    with pytest.raises(MarkRefused, match="cannot be read"):
        admin_proposal(cat, team / locked_pdf.name, "delete", None, None, NOW)


# --- 批准、拒绝、取消 ---------------------------------------------------------------------------------

@pytest.fixture
def proposed(cat, samples, tmp_path):
    """一个删除副本的提议和一个降级的提议，按动作。"""
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    video(home / "talk.mp4", size="1280x720", seconds=2)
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


# --- 执行 ---------------------------------------------------------------------------------------------

def test_nothing_is_carried_out_before_its_day(cat, proposed, tmp_path):
    approve(cat, [proposed["delete"].id], "anna", NOW)
    assert run_due(cat, tmp_path / "data", NOW + timedelta(days=6), "anna") == []
    assert (tmp_path / "home" / "Roadmap (1).pdf").exists()


def test_a_copy_is_deleted_on_its_day_and_the_kept_one_stays(cat, proposed, samples, tmp_path):
    approve(cat, [proposed["delete"].id], "anna", NOW)
    [mark] = run_due(cat, tmp_path / "data", NOW + timedelta(days=7), "anna")
    assert (mark.status, mark.outcome) == ("done", f"deleted; {(tmp_path / 'team' / 'Roadmap.pdf').resolve()} stays")
    assert not (tmp_path / "home" / "Roadmap (1).pdf").exists() and (tmp_path / "team" / "Roadmap.pdf").exists()
    [row] = [r for r in Inventory(cat).files(("removed",))]
    assert (row.path.name, row.note) == ("Roadmap (1).pdf", "deleted in clean-up")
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
    assert run_due(cat, tmp_path / "data", NOW + timedelta(days=7), "anna")[0].outcome == "deleted"
    assert not (team / "empty.txt").exists()


def test_level_a_and_a_prime_put_the_package_in_the_files_place_and_delete_the_file(cat, samples, documents, tmp_path):
    team = place_with(tmp_path / "team", samples.video_no_audio, documents.files[".docx"])
    aged(team / "no audio.mp4", team / "Report.docx")
    scan_place(cat, team, name="Team site", kind="shared_site")
    data, out = tmp_path / "data", tmp_path / "out"
    process_recording(team / "no audio.mp4", catalogue=cat, data_dir=data, out_dir=out)
    process_document(team / "Report.docx", catalogue=cat, data_dir=data, out_dir=out)
    refresh_proposals(cat, NOW)
    approve(cat, [m.id for m in Marks(cat).all(("proposed",))], "anna", NOW)
    done = run_due(cat, data, NOW + timedelta(days=30), "anna")
    assert sorted(m.outcome for m in done) == ["replaced by Report.slim", "replaced by no audio.slim"]
    assert sorted(p.name for p in team.iterdir() if not p.name.startswith(".")) == ["Report.slim", "no audio.slim"]
    for package in ("Report.slim", "no audio.slim"):
        assert sorted(p.name for p in (team / package).iterdir()) == ["figures", "manifest.json", "slides",
                                                                       "thumbnails"]
    assert len(list((team / "Report.slim" / "figures").iterdir())) == 1  # the chart in the document


def test_level_b_makes_a_video_a_picture_and_a_pdf_smaller_in_their_place(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    talk = video(team / "talk.mp4")
    snapshot = photo(team / "photo.png")
    report = pdf_with_picture(team / "report.pdf", picture(tmp_path / "inside.png", size=(3840, 2160)))
    before = {path.name: path.stat().st_size for path in (talk, snapshot, report)}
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


# --- 命令行 --------------------------------------------------------------------------------------------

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
    assert out[0] == "1 new, 0 still standing, 0 withdrawn"
    mark_id = out[1].split()[0].lstrip("#")
    assert out[1] == f"#{mark_id} proposed: delete, frees {samples.pdf.stat().st_size / 1000:.1f} KB"
    with pytest.raises(SystemExit):
        main(["--data", data, "cleanup", "approve"])  # every id has to be given
    assert main(["--data", data, "cleanup", "approve", mark_id, "--on", "2000-01-01"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == f"#{mark_id} approved, on 01 Jan 2000: delete, frees 2.6 KB"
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
    assert capsys.readouterr().err == "refused: it is the only copy of its content, so it is never deleted\n"
    assert main(["--data", data, "cleanup", "mark", str(tmp_path / "elsewhere.pdf"), "--delete"]) == 2
    assert capsys.readouterr().err == f"refused: {(tmp_path / 'elsewhere.pdf').resolve()} is not a file found in a " \
                                      "scanned place\n"
    assert main(["--data", data, "cleanup", "mark", str(team / "Kick off.mp4"), "--downgrade", "B", "--to", "360"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].endswith("proposed: downgrade to level B, 360p, frees about " + out[0].split("about ")[1])
    assert out[2] == "  why: marked by the admin"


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
