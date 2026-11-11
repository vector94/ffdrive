import getpass
import os
import subprocess
import sys
from datetime import UTC, datetime

import pymupdf
import pytest

from conftest import place_with
from slimstore import scan
from slimstore.inventory import Inventory, OverlappingPlaceError
from slimstore.pdfs import add_pdf
from slimstore.probe import sha256_of
from slimstore.scan import revision_from_name, scan_place


def test_a_scan_lists_every_file_with_its_details(cat, samples, tmp_path):
    folder = place_with(tmp_path / "team", samples.pdf, notes="minutes")
    report = scan_place(cat, folder, name="Team site", kind="shared_site")
    assert (report.files, report.new, report.by_kind["pdf"][0], report.by_kind["other"][0]) == (2, 2, 1, 1)
    row = next(f for f in Inventory(cat).files() if f.path.name == "Roadmap.pdf")
    assert row.owner == getpass.getuser() and row.size_bytes == samples.pdf.stat().st_size and row.modified_at


def test_empty_unreadable_and_locked_files_are_flagged(cat, locked_pdf, tmp_path):
    folder = place_with(tmp_path / "team", locked_pdf)
    (folder / "empty.txt").touch()
    secret = folder / "secret.txt"
    secret.write_text("salaries")
    secret.chmod(0)
    try:
        report = scan_place(cat, folder, name="Team site", kind="shared_site")
    finally:
        secret.chmod(0o600)
    rows = {f.path.name: f for f in Inventory(cat).files(("active", "empty", "unreadable"))}
    assert (rows["empty.txt"].state, rows["empty.txt"].content_id) == ("empty", None)
    assert rows["secret.txt"].state == "unreadable" and rows["secret.txt"].note
    assert rows["secret.txt"].content_id is None
    locked = rows["Locked roadmap.pdf"]
    assert (locked.state, locked.note) == ("unreadable", "password-protected") and locked.content_id is not None
    assert (report.files, report.empty, report.unreadable) == (3, 1, 2)
    assert report.by_kind == {"pdf": (1, locked_pdf.stat().st_size), "other": (2, 8)}


def test_the_totals_count_the_files_that_cannot_be_opened_too(cat, samples, locked_pdf, tmp_path):
    folder = place_with(tmp_path / "team", samples.pdf, locked_pdf)
    report = scan_place(cat, folder, name="Team site", kind="shared_site")
    both = samples.pdf.stat().st_size + locked_pdf.stat().st_size
    assert report.total_bytes == both and report.by_kind["pdf"] == (2, both)


def test_a_rescan_marks_moved_and_deleted_files_removed(cat, samples, tmp_path):
    folder = place_with(tmp_path / "team", samples.pdf, notes="minutes")
    scan_place(cat, folder, name="Team site", kind="shared_site")
    pdf = next(f for f in Inventory(cat).files() if f.path.name == "Roadmap.pdf")
    (folder / "sub").mkdir()
    (folder / "Roadmap.pdf").rename(folder / "sub" / "Roadmap.pdf")
    (folder / "notes.txt").unlink()
    report = scan_place(cat, folder, name="Team site", kind="shared_site")
    assert report.removed == 2
    assert [(f.path, f.state, f.content_id) for f in Inventory(cat).files()] == [
        ((folder / "sub" / "Roadmap.pdf").resolve(), "active", pdf.content_id)]


def test_a_rescan_does_not_hash_unchanged_files(cat, samples, tmp_path, monkeypatch):
    folder = place_with(tmp_path / "team", samples.pdf, notes="minutes")
    scan_place(cat, folder, name="Team site", kind="shared_site")
    hashed = []
    monkeypatch.setattr(scan, "sha256_of", lambda path: hashed.append(path.name) or sha256_of(path))
    scan_place(cat, folder, name="Team site", kind="shared_site")
    assert hashed == []


def test_a_changed_file_is_hashed_again_and_counted_changed(cat, samples, tmp_path, monkeypatch):
    folder = place_with(tmp_path / "team", samples.pdf, notes="minutes")
    scan_place(cat, folder, name="Team site", kind="shared_site")
    (folder / "notes.txt").write_text("minutes, corrected")
    hashed = []
    monkeypatch.setattr(scan, "sha256_of", lambda path: hashed.append(path.name) or sha256_of(path))
    report = scan_place(cat, folder, name="Team site", kind="shared_site")
    assert hashed == ["notes.txt"] and (report.files, report.new, report.changed, report.removed) == (2, 0, 1, 0)


def test_a_file_that_can_be_opened_again_is_read_on_the_next_scan(cat, tmp_path):
    folder = place_with(tmp_path / "team", notes="minutes")
    (folder / "notes.txt").chmod(0)
    try:
        scan_place(cat, folder, name="Team site", kind="shared_site")
    finally:
        (folder / "notes.txt").chmod(0o600)  # the same size and time: only the permission changed
    report = scan_place(cat, folder, name="Team site", kind="shared_site")
    [row] = Inventory(cat).files()
    assert (row.state, row.sha256, report.changed) == ("active", sha256_of(folder / "notes.txt"), 1)


def test_overlapping_places_are_refused(cat, tmp_path):
    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    scan_place(cat, root, name="Team", kind="shared_site")
    for folder, name in [(root / "sub", "Sub"), (tmp_path, "All"), (root, "Team again")]:
        with pytest.raises(OverlappingPlaceError, match="the place 'Team'"):
            scan_place(cat, folder, name=name, kind="folder")
    assert [name for (name,) in cat.connection.execute("SELECT name FROM places")] == ["Team"]


def test_symbolic_links_are_not_followed(cat, samples, tmp_path):
    folder = place_with(tmp_path / "team", samples.pdf)
    (folder / "loop").symlink_to(folder, target_is_directory=True)
    (folder / "Shortcut.pdf").symlink_to(folder / "Roadmap.pdf")
    report = scan_place(cat, folder, name="Team site", kind="shared_site")
    assert report.files == 1 and report.by_kind["pdf"][0] == 1


def test_pipes_and_other_special_files_are_left_out(cat, tmp_path, monkeypatch):
    folder = place_with(tmp_path / "team", notes="minutes")
    os.mkfifo(folder / "pipe")
    def hash_but_never_the_pipe(path):  # reading a pipe would wait for ever
        assert path.name != "pipe"
        return sha256_of(path)
    monkeypatch.setattr(scan, "sha256_of", hash_but_never_the_pipe)
    assert scan_place(cat, folder, name="Team site", kind="shared_site").files == 1


def test_the_kind_comes_from_the_extension(cat, tmp_path):
    folder = tmp_path / "team"
    folder.mkdir()
    for name in ("deck.pptx", "talk.MP4", "notes.txt"):
        (folder / name).write_text(name)
    report = scan_place(cat, folder, name="Team site", kind="shared_site")
    assert report.by_kind == {"pptx": (1, 9), "recording": (1, 8), "other": (1, 9)} and report.total_bytes == 26
    assert sorted(kind for (kind,) in cat.connection.execute("SELECT kind FROM contents")) == [
        "other", "pptx", "recording"]


def test_hidden_files_and_folders_are_left_out(cat, tmp_path):
    folder = place_with(tmp_path / "team", notes="minutes")  # with an empty .DS_Store
    (folder / ".git").mkdir()
    (folder / ".git" / "config").write_text("[core]")
    assert scan_place(cat, folder, name="Team site", kind="shared_site").files == 1


@pytest.mark.parametrize("name, rev", [
    ("Roadmap rev B.pdf", "B"), ("spec_v2.pdf", "2"), ("LZT R1A.pdf", "R1A"), ("Roadmap.pdf", None),
    ("Design Review.pdf", None), ("Revenue plan.pdf", None), ("revB.pdf", "B"), ("Roadmap rev PA1.pdf", "PA1"),
    ("Revision 12.pdf", "12"), ("Roadmap rev.pdf", None)])
def test_revision_from_name(name, rev):
    assert revision_from_name(name) == rev


def test_a_pdf_gives_its_author_title_and_revision(cat, tmp_path):
    folder = tmp_path / "team"
    folder.mkdir()
    with pymupdf.open() as doc:
        doc.new_page()
        doc.set_metadata({"author": "Anna", "title": "Roadmap 2027"})
        doc.save(folder / "Roadmap rev B.pdf")
    scan_place(cat, folder, name="Team site", kind="shared_site")
    [row] = Inventory(cat).files()
    assert (row.author, row.title, row.revision) == ("Anna", "Roadmap 2027", "B")
    st = (folder / "Roadmap rev B.pdf").stat()
    assert row.modified_at == datetime.fromtimestamp(st.st_mtime, UTC)
    assert row.created_at == datetime.fromtimestamp(getattr(st, "st_birthtime", st.st_ctime), UTC)


def test_a_damaged_pdf_is_flagged_and_keeps_its_fingerprint(cat, tmp_path):
    folder = tmp_path / "team"
    folder.mkdir()
    (folder / "broken.pdf").write_bytes(b"not a pdf")
    scan_place(cat, folder, name="Team site", kind="shared_site")
    [row] = Inventory(cat).files(("unreadable",))
    assert (row.note, row.sha256) == ("not a PDF, or damaged", sha256_of(folder / "broken.pdf"))


def test_a_folder_that_cannot_be_opened_is_reported_but_is_not_a_file(cat, tmp_path):
    folder = place_with(tmp_path / "team", notes="minutes")
    hr = folder / "HR"
    hr.mkdir()
    (hr / "salaries.txt").write_text("secret")
    hr.chmod(0)
    try:
        report = scan_place(cat, folder, name="Team site", kind="shared_site")
    finally:
        hr.chmod(0o700)
    [row] = Inventory(cat).files(("unreadable",))
    assert (row.path.name, row.note) == ("HR", "this folder cannot be opened: Permission denied")
    assert (report.files, report.unreadable, report.total_bytes, report.by_kind) == (1, 1, 7, {"other": (1, 7)})


def test_files_inside_a_folder_that_can_no_longer_be_opened_become_unreadable(cat, tmp_path):
    folder = place_with(tmp_path / "team")
    (folder / "sub").mkdir()
    (folder / "sub" / "a.txt").write_text("minutes")
    scan_place(cat, folder, name="Team site", kind="shared_site")
    [before] = Inventory(cat).files()
    (folder / "sub").chmod(0)
    try:
        report = scan_place(cat, folder, name="Team site", kind="shared_site")
    finally:
        (folder / "sub").chmod(0o700)
    a = next(f for f in Inventory(cat).files(("unreadable",)) if f.path.name == "a.txt")
    assert (a.state, a.note, a.content_id) == ("unreadable", "its folder cannot be opened", before.content_id)
    assert (report.files, report.removed, report.total_bytes) == (1, 0, 7)


def test_a_folder_inside_a_folder_that_can_no_longer_be_opened_stays_a_folder(cat, tmp_path):
    folder = place_with(tmp_path / "team")
    inner = folder / "sub" / "inner"
    inner.mkdir(parents=True)
    inner.chmod(0)
    try:
        scan_place(cat, folder, name="Team site")
        (folder / "sub").chmod(0)
        try:
            report = scan_place(cat, folder, name="Team site")
        finally:
            (folder / "sub").chmod(0o700)
    finally:
        inner.chmod(0o700)
    assert sorted((f.path.name, f.note) for f in Inventory(cat).files(("unreadable",))) == [
        ("inner", "this folder cannot be opened: Permission denied"),
        ("sub", "this folder cannot be opened: Permission denied")]
    assert (report.files, report.unreadable, report.removed) == (0, 1, 0)


def test_files_come_back_when_their_folder_can_be_opened_again(cat, tmp_path):
    folder = place_with(tmp_path / "team")
    (folder / "sub").mkdir()
    (folder / "sub" / "a.txt").write_text("minutes")
    scan_place(cat, folder, name="Team site", kind="shared_site")
    (folder / "sub").chmod(0)
    try:
        scan_place(cat, folder, name="Team site", kind="shared_site")
    finally:
        (folder / "sub").chmod(0o700)
    report = scan_place(cat, folder, name="Team site", kind="shared_site")
    assert [(f.path.name, f.state) for f in Inventory(cat).files(("active", "empty", "unreadable"))] == [
        ("a.txt", "active")]
    assert (report.files, report.new, report.changed, report.removed, report.unreadable) == (1, 0, 1, 0, 0)


def test_a_place_whose_folder_cannot_be_opened_is_left_as_it_was(cat, tmp_path):
    folder = place_with(tmp_path / "team", notes="minutes")
    scan_place(cat, folder, name="Team site", kind="shared_site")
    folder.chmod(0)
    try:
        with pytest.raises(PermissionError):
            scan_place(cat, folder, name="Team site", kind="shared_site")
    finally:
        folder.chmod(0o700)
    assert [(f.path.name, f.state) for f in Inventory(cat).files()] == [("notes.txt", "active")]


def test_a_missing_folder_is_refused(cat, tmp_path):
    with pytest.raises(NotADirectoryError, match="no such folder"):
        scan_place(cat, tmp_path / "gone", name="Team site", kind="folder")
    assert cat.connection.execute("SELECT count(*) FROM places").fetchone()[0] == 0


def test_a_content_found_only_by_the_scanner_is_not_a_source(cat, samples, tmp_path):
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    assert cat.sources() == [] and cat.find_source_by_sha256(sha256_of(samples.pdf)) is None


def test_deleting_results_keeps_a_content_a_scanned_file_points_to(cat, samples, tmp_path):
    add_pdf(cat, samples.pdf)
    [source] = cat.sources()
    scan_place(cat, place_with(tmp_path / "team", samples.pdf_copy), name="Team site", kind="shared_site")
    cat.delete_source(source.id)
    [row] = Inventory(cat).files()
    assert row.content_id == source.id and cat.sources() == []


def test_deleting_results_forgets_the_package_of_a_content_a_scanned_file_points_to(cat, samples, tmp_path):
    scan_place(cat, place_with(tmp_path / "videos", samples.video), name="Recordings", kind="recording_platform")
    rec = cat.add_source("recording", samples.video, samples.video.stat().st_size, sha256_of(samples.video))
    cat.set_package(rec, tmp_path / "Kick off.slim", 1000)
    cat.delete_source(rec)
    [row] = Inventory(cat).files()
    assert row.content_id == rec and cat.package_of(rec) is None


def test_the_scanner_never_loads_opencv():
    code = "import sys, slimstore.scan; sys.exit('cv2' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0
