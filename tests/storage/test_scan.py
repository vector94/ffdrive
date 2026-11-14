import getpass
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pymupdf
import pytest

from conftest import place_with
from ffdrive.storage import scan
from ffdrive.storage.content import content_fingerprint
from ffdrive.core.db import connect
from ffdrive.storage.inventory import Inventory, OverlappingPlaceError, PlaceRefused
from ffdrive.core.kinds import content_kind
from ffdrive.processing.pdfs import add_pdf
from ffdrive.core.probe import sha256_of
from ffdrive.storage.scan import revision_from_name, scan_place


def test_a_quick_scan_reads_only_what_was_saved_since_the_last_scan(cat, tmp_path):
    folder = place_with(tmp_path / "team", notes="minutes")
    (folder / "old.txt").write_text("gone soon")
    (folder / "plan.txt").write_text("plan")
    scan_place(cat, folder, name="Team site")
    # as if the last scan began two hours from now: every file here was saved before it
    cat.connection.execute("UPDATE places SET scanned_at = now() + interval '2 hours'")
    notes = folder / "notes.txt"
    os.utime(notes, (notes.stat().st_atime + 60, notes.stat().st_mtime))  # read, never changed
    (folder / "plan.txt").write_text("plan, revised")  # its size and modified time change: read again
    (folder / "old.txt").unlink()
    (folder / "new.txt").write_text("agenda")
    report = scan_place(cat, folder, name="Team site", quick=True)
    assert (report.files, report.new, report.changed, report.removed, report.unchanged) == (3, 1, 1, 1, 1)
    assert {f.path.name: f.size_bytes for f in Inventory(cat).files()}["plan.txt"] == len("plan, revised")
    assert scan_place(cat, folder, name="Team site").changed == 0  # a scan by hand finds nothing more


def test_pieces_headers_follow_a_revision_a_scan_reads_anew(cat, samples, tmp_path):
    from ffdrive.search.pieces import rebuild_pieces

    folder = place_with(tmp_path / "team")
    pdf = folder / "Roadmap rev B.pdf"
    pdf.write_bytes(samples.pdf.read_bytes())
    content_id = cat.get_slide(add_pdf(cat, pdf)[0]).origin_source_id
    scan_place(cat, folder, name="Team site")
    cat.connection.execute("UPDATE files SET revision = NULL, date_source = 'unknown'")  # as migration 020 leaves it
    rebuild_pieces(cat, content_id)
    assert not any("Rev B" in piece.resolved_text for piece in cat.pieces_of(content_id))
    scan_place(cat, folder, name="Team site")
    assert all("Rev B" in piece.resolved_text for piece in cat.pieces_of(content_id))


def test_a_scan_lists_every_file_with_its_details(cat, samples, tmp_path):
    folder = place_with(tmp_path / "team", samples.pdf, notes="minutes")
    report = scan_place(cat, folder, name="Team site", kind="shared_site")
    assert (report.files, report.new, report.by_kind["pdf"][0], report.by_kind["document"][0]) == (2, 2, 1, 1)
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
    assert report.by_kind == {"pdf": (1, locked_pdf.stat().st_size), "document": (2, 8)}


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


@pytest.mark.parametrize("first, second, refusal", [("Team", "team", "is already scanned as the place 'A'"),
                                                     ("Team", "team/Sub", "is inside the place 'A'"),
                                                     ("Team/Sub", "TEAM", "holds the place 'A'")])
def test_letter_case_never_hides_an_overlap_with_another_place(cat, tmp_path, first, second, refusal):
    (tmp_path / "Team" / "Sub").mkdir(parents=True)
    if not (tmp_path / "team").exists():
        pytest.skip("this volume tells letter case apart, so Team and team are two folders")
    scan_place(cat, tmp_path / first, name="A")
    with pytest.raises(OverlappingPlaceError, match=refusal):
        scan_place(cat, tmp_path / second, name="B")


def test_a_folder_reached_through_a_firmlink_is_the_same_folder(cat, tmp_path):
    team = place_with(tmp_path / "team", notes="minutes").resolve()
    firmlinked = Path("/System/Volumes/Data") / team.relative_to("/")  # macOS: the data volume, where the folder is
    if not firmlinked.is_dir() or not firmlinked.samefile(team):
        pytest.skip("no firmlink to the data volume on this computer")
    scan_place(cat, team, name="A")
    with pytest.raises(OverlappingPlaceError, match="is already scanned as the place 'A'"):
        scan_place(cat, firmlinked, name="B")


def test_a_rescan_with_the_folder_in_other_letter_case_keeps_the_place_as_it_was(cat, tmp_path):
    team = place_with(tmp_path / "Team", notes="minutes")
    if not (tmp_path / "team").exists():
        pytest.skip("this volume tells letter case apart, so Team and team are two folders")
    scan_place(cat, team, name="Team site")
    report = scan_place(cat, tmp_path / "team", name="Team site")
    assert (report.files, report.new, report.changed, report.removed) == (1, 0, 0, 0)
    [row] = Inventory(cat).files()
    stored_root = cat.connection.execute("SELECT root FROM places").fetchone()[0]
    assert (stored_root, row.path) == (str(team.resolve()), team.resolve() / "notes.txt")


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
    for name in ("deck.pptx", "talk.MP4", "notes.csv", "chart.PNG"):
        (folder / name).write_text(name)
    report = scan_place(cat, folder, name="Team site", kind="shared_site")
    assert report.by_kind == {"pptx": (1, 9), "recording": (1, 8), "other": (1, 9), "image": (1, 9)}
    assert report.total_bytes == 35
    assert sorted(kind for (kind,) in cat.connection.execute("SELECT kind FROM contents")) == [
        "image", "other", "pptx", "recording"]


def test_hidden_files_and_folders_are_left_out(cat, tmp_path):
    folder = place_with(tmp_path / "team", notes="minutes")  # with an empty .DS_Store
    (folder / ".git").mkdir()
    (folder / ".git" / "config").write_text("[core]")
    assert scan_place(cat, folder, name="Team site", kind="shared_site").files == 1


@pytest.mark.parametrize("name, kind", [("a.pdf", "pdf"), ("b.PPTX", "pptx"), ("c.mov", "recording"),
                                        ("d.docx", "document"), ("e.txt", "document"), ("f.Jpeg", "image"),
                                        ("g.webp", "image"), ("h.csv", "other"), ("i", "other")])
def test_the_content_kind_comes_from_the_extension(name, kind):
    assert content_kind(Path(name)) == kind


@pytest.mark.parametrize("name, rev", [
    ("Roadmap rev B.pdf", "B"), ("spec_v2.pdf", "2"), ("LZT R1A.pdf", "R1A"), ("Roadmap.pdf", None),
    ("Design Review.pdf", None), ("Revenue plan.pdf", None), ("revB.pdf", "B"), ("Roadmap rev PA1.pdf", "PA1"),
    ("Revision 12.pdf", "12"), ("Roadmap rev.pdf", None), ("Roadmap_rev_B.pdf", "B"), ("LZT_R1A.pdf", "R1A"),
    ("LZT1234_R1A.pdf", "R1A"), ("Roadmap rev B_final.pdf", "B"), ("spec_v2_draft.pdf", "2"), ("Prev 2.pdf", None),
    ("Spec Rev 1.1.pdf", "1.1"), ("Spec_Rev_1.2.3.pdf", "1.2.3"), ("Plan rev. 2.pdf", "2"), ("Plan rev.3.pdf", "3"),
    ("Revenue 2.1.pdf", None)])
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


def pdf_with_raw_title(path: Path, raw_title: bytes) -> Path:
    """A one-page PDF whose title is the given PDF string, written exactly as it is."""
    with pymupdf.open() as doc:
        doc.new_page()
        doc.set_metadata({"title": "placeholder"})
        doc.save(path)
    with pymupdf.open(path) as doc:
        info = int(doc.xref_get_key(-1, "Info")[1].split()[0])
        doc.xref_set_key(info, "Title", raw_title.decode("latin-1"))
        doc.saveIncr()
    return path


@pytest.mark.parametrize("raw_title, stored", [
    (b"<FEFF005200000061>", "Ra"),  # "R", NUL, "a": PostgreSQL text cannot hold a NUL
    (b"<FEFFD800>", "???")])  # half of a character pair: PyMuPDF gives three characters UTF-8 cannot hold
def test_a_pdf_with_an_odd_title_does_not_stop_the_scan(cat, tmp_path, raw_title, stored):
    folder = place_with(tmp_path / "team", notes="minutes")
    pdf_with_raw_title(folder / "odd.pdf", raw_title)
    report = scan_place(cat, folder, name="Team site")
    rows = {f.path.name: f for f in Inventory(cat).files()}
    assert (report.files, sorted(rows)) == (2, ["notes.txt", "odd.pdf"])
    assert rows["odd.pdf"].title == stored


def test_a_damaged_pdf_is_flagged_and_keeps_its_fingerprint(cat, tmp_path):
    folder = tmp_path / "team"
    folder.mkdir()
    (folder / "broken.pdf").write_bytes(b"not a pdf")
    scan_place(cat, folder, name="Team site", kind="shared_site")
    [row] = Inventory(cat).files(("unreadable",))
    assert (row.note, row.sha256) == ("not a PDF, or damaged", sha256_of(folder / "broken.pdf"))


def test_a_folder_that_cannot_be_opened_is_listed_but_not_stored(cat, tmp_path):
    folder = place_with(tmp_path / "team", notes="minutes")
    hr = folder / "HR"
    hr.mkdir()
    (hr / "salaries.txt").write_text("secret")
    hr.chmod(0)
    try:
        report = scan_place(cat, folder, name="Team site", kind="shared_site")
    finally:
        hr.chmod(0o700)
    assert report.unopened_folders == [(hr.resolve(), "Permission denied")]
    assert Inventory(cat).files(("unreadable",)) == []
    assert (report.files, report.unreadable, report.total_bytes, report.by_kind) == (1, 0, 7, {"document": (1, 7)})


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
    [a] = Inventory(cat).files(("unreadable",))
    assert (a.path.name, a.note, a.content_id) == ("a.txt", "its folder cannot be opened", before.content_id)
    assert report.unopened_folders == [((folder / "sub").resolve(), "Permission denied")]
    assert (report.files, report.unreadable, report.removed, report.total_bytes) == (1, 1, 0, 7)


def test_a_folder_that_can_be_listed_but_not_searched_does_not_stop_the_scan(cat, tmp_path):
    folder = place_with(tmp_path / "place")
    (folder / "ok.txt").write_text("ok")
    ro = folder / "ro"
    (ro / "deeper").mkdir(parents=True)
    (ro / "inside.txt").write_text("inside")
    (ro / "deeper" / "x.txt").write_text("x")
    scan_place(cat, folder, name="Team site")
    ro.chmod(0o600)  # its names can be read, but nothing in it can be looked at
    try:
        report = scan_place(cat, folder, name="Team site")
    finally:
        ro.chmod(0o700)
    rows = {f.path.relative_to(folder.resolve()).as_posix(): (f.state, f.note)
            for f in Inventory(cat).files(("active", "unreadable"))}
    assert rows == {"ok.txt": ("active", None), "ro/inside.txt": ("unreadable", "its folder cannot be opened"),
                    "ro/deeper/x.txt": ("unreadable", "its folder cannot be opened")}
    assert report.unopened_folders == [(ro.resolve(), "Permission denied")]


def test_the_folders_that_cannot_be_opened_are_listed_by_path(cat, tmp_path):
    folder = place_with(tmp_path / "team")
    for name, mode in (("a", 0), ("b", 0o600)):  # "a" cannot be listed, "b" cannot be searched
        (folder / name).mkdir()
        (folder / name / "x.txt").write_text("x")
        (folder / name).chmod(mode)
    try:
        report = scan_place(cat, folder, name="Team site")
    finally:
        for name in ("a", "b"):
            (folder / name).chmod(0o700)
    assert [path.name for path, _ in report.unopened_folders] == ["a", "b"]


def test_a_folder_gone_while_scanning_is_skipped(cat, tmp_path, monkeypatch):
    folder = place_with(tmp_path / "team", notes="minutes")
    real_walk = os.walk

    def walk_after_a_folder_went(top, onerror=None, followlinks=False):
        onerror(FileNotFoundError(2, "No such file or directory", str(folder.resolve() / "gone")))
        yield from real_walk(top, onerror=onerror, followlinks=followlinks)

    monkeypatch.setattr(scan.os, "walk", walk_after_a_folder_went)
    report = scan_place(cat, folder, name="Team site")
    assert (report.files, report.unopened_folders) == (1, [])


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
    assert report.unopened_folders == []


@pytest.mark.parametrize("mode", [0, 0o600])  # not listed at all, or listed but not searched
def test_a_place_whose_folder_cannot_be_opened_is_left_as_it_was(cat, tmp_path, mode):
    folder = place_with(tmp_path / "team", notes="minutes")
    scan_place(cat, folder, name="Team site", kind="shared_site")
    folder.chmod(mode)
    try:
        with pytest.raises(PermissionError) as refused:
            scan_place(cat, folder, name="Team site", kind="shared_site")
    finally:
        folder.chmod(0o700)
    assert refused.value.filename == str(folder.resolve())
    assert [(f.path.name, f.state) for f in Inventory(cat).files()] == [("notes.txt", "active")]


def test_a_scan_that_fails_partway_leaves_nothing_behind(cat, tmp_path, monkeypatch):
    folder = tmp_path / "team"
    folder.mkdir()
    for name in ("a.txt", "b.txt"):
        (folder / name).write_text(name)
    written = []  # the files rows already written when the second file fails

    def fail_on_the_second_file(path):
        if path.name == "b.txt":
            written.append(cat.connection.execute("SELECT count(*) FROM files").fetchone()[0])
            raise RuntimeError("the disk stopped answering")
        return sha256_of(path)

    monkeypatch.setattr(scan, "sha256_of", fail_on_the_second_file)
    with pytest.raises(RuntimeError):
        scan_place(cat, folder, name="Team site", kind="shared_site")
    counts = [cat.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
              for table in ("places", "files", "contents")]
    assert (written, counts) == ([1], [0, 0, 0])


def test_a_scan_is_refused_at_once_while_another_one_runs(cat, db, tmp_path):
    folder = place_with(tmp_path / "team", notes="minutes")
    cat.connection.execute("SET lock_timeout = '5s'")  # a scan that waited for the other one would fail, not hang
    with connect(db) as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(hashtext('ffdrive-scan'))")  # a scan in another process
        with pytest.raises(PlaceRefused, match="^a scan is already running$"):
            scan_place(cat, folder, name="Team site")
    counts = [cat.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
              for table in ("places", "files", "contents")]
    assert counts == [0, 0, 0]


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
    cat.set_package(rec, tmp_path / "Kick off.ffdrive", 1000)
    cat.delete_source(rec)
    [row] = Inventory(cat).files()
    assert row.content_id == rec and cat.package_of(rec) is None


def test_without_unix_user_names_as_on_windows_the_owner_is_left_unknown(cat, tmp_path, monkeypatch):
    monkeypatch.setattr(scan, "pwd", None)
    scan_place(cat, place_with(tmp_path / "team", notes="minutes"), name="Team site")
    [row] = Inventory(cat).files()
    assert row.owner is None and row.state == "active"


def test_the_scanner_never_loads_opencv():
    code = "import sys, ffdrive.storage.scan; sys.exit('cv2' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


def fingerprints(cat) -> dict[str, tuple]:
    """The SHA-256 of each content's bytes -> (method, content fingerprint, why the content cannot be read)."""
    return {sha: (method, content, note) for sha, method, content, note in cat.connection.execute(
        "SELECT sha256, content_method, content_sha256, content_note FROM contents")}


def test_a_scan_stores_each_contents_fingerprint(cat, samples, documents, tmp_path):
    folder = place_with(tmp_path / "team", samples.pdf, documents.files[".docx"], documents.broken[".png"],
                        notes="minutes")
    scan_place(cat, folder, name="Team site", kind="shared_site")
    found = fingerprints(cat)
    assert found[sha256_of(samples.pdf)][:2] == ("pdf-objects-1", content_fingerprint(samples.pdf, "").sha256)
    assert found[sha256_of(documents.files[".docx"])][0] == "office-parts-1"
    assert found[sha256_of(folder / "notes.txt")] == ("bytes", sha256_of(folder / "notes.txt"), None)
    assert found[sha256_of(documents.broken[".png"])] == ("pixels-1", None, "not a picture, or damaged")
    assert {row.state for row in Inventory(cat).files(("active", "unreadable"))} == {"active"}


def test_a_second_scan_and_a_second_copy_compute_no_fingerprint_again(cat, samples, tmp_path, monkeypatch):
    computed = []
    real = scan.content_fingerprint
    monkeypatch.setattr(scan, "content_fingerprint", lambda path, sha: computed.append(path.name) or real(path, sha))
    team = place_with(tmp_path / "team", samples.pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, team, name="Team site")
    scan_place(cat, place_with(tmp_path / "home", samples.pdf_copy), name="Personal drive", kind="personal_drive")
    assert computed == ["Roadmap.pdf"]


@pytest.mark.parametrize("stored", [None, "pdf-objects-0"])
def test_a_fingerprint_missing_or_made_by_an_older_method_is_made_at_the_next_scan(cat, samples, tmp_path, stored):
    team = place_with(tmp_path / "team", samples.pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    expected = fingerprints(cat)
    cat.connection.execute("UPDATE contents SET content_method = %s, content_sha256 = NULL", (stored,))
    scan_place(cat, team, name="Team site")  # the file is unchanged, so it is not read for its SHA-256
    assert fingerprints(cat) == expected


def test_clean_ups_pointers_and_placed_smaller_versions_are_not_files_of_the_place(cat, tmp_path):
    team = place_with(tmp_path / "team", notes="minutes")
    (team / "Roadmap (1).pdf.ffdrive.html").write_text("<p>a pointer</p>")
    package = team / "Kick off.ffdrive"
    (package / "slides").mkdir(parents=True)
    (package / "manifest.json").write_text('{"source": {"sha256": "' + "a" * 64 + '"}}')
    (package / "slides" / "1.webp").write_bytes(b"picture")
    (team / "Notes.ffdrive").mkdir()  # a folder of the place that only ends like a package: no manifest
    (team / "Notes.ffdrive" / "todo.txt").write_text("call Anna")
    report = scan_place(cat, team, name="Team site", kind="shared_site")
    assert sorted(r.path.name for r in Inventory(cat).files(("active",))) == ["notes.txt", "todo.txt"]
    assert report.files == 2
