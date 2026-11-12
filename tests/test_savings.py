from pathlib import Path

import pytest

from conftest import place_with
from slimstore.inventory import Inventory
from slimstore.models import FileSaving
from slimstore.pdfs import add_pdf
from slimstore.probe import sha256_of
from slimstore.savings import savings_report
from slimstore.scan import BEHIND_A_FOLDER, scan_place


def processed(cat, recording: Path, package_bytes: int = 1000) -> int:
    """What processing a recording leaves in the catalogue: its content, added for processing, with a package."""
    content = cat.add_source("recording", recording, recording.stat().st_size, sha256_of(recording))
    cat.set_package(content, recording.with_suffix(".slim"), package_bytes)
    return content


def recording_found(cat, folder: Path, *, state: str, package_bytes: int) -> None:
    """A 5,000-byte recording found in a place, in this state, whose content has a package of this size."""
    inventory = Inventory(cat)
    place = inventory.ensure_place("Recordings", "recording_platform", folder)
    content = inventory.upsert_content("ab" * 32, "recording", 5000)
    inventory.record_file(place, folder / "talk.mp4", size_bytes=5000, created_at=None, modified_at=None,
                          owner="anna", state=state, content_id=content)
    cat.set_package(content, folder / "talk.slim", package_bytes)


def test_duplicates_are_counted_and_own_data_is_added(cat, samples, tmp_path):
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    scan_place(cat, place_with(tmp_path / "home", samples.pdf_copy), name="Personal drive", kind="personal_drive")
    r = savings_report(cat, tmp_path / "data")
    size = samples.pdf.stat().st_size
    assert r.before_bytes == 2 * size and r.by_cause["duplicates"] == size
    assert r.after_bytes == size + r.own_data_bytes and r.own_data_bytes > 0
    assert r.saved_share == pytest.approx((r.before_bytes - r.after_bytes) / r.before_bytes)
    assert r.saved_bytes == r.before_bytes - r.after_bytes  # own data included, so less than the duplicate


def test_each_file_says_what_it_takes_before_and_after_and_why(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    size = samples.pdf.stat().st_size
    assert savings_report(cat, tmp_path / "data").files == [  # by place name, so the copy that goes comes first
        FileSaving(home.resolve() / "Roadmap (1).pdf", "Personal drive", size, 0, "duplicate"),
        FileSaving(team.resolve() / "Roadmap.pdf", "Team site", size, size, "kept")]


def test_a_processed_recording_counts_its_smaller_version(cat, samples, tmp_path):
    folder = place_with(tmp_path / "videos", samples.video)
    scan_place(cat, folder, name="Recordings", kind="recording_platform")
    processed(cat, folder / samples.video.name, package_bytes=1000)
    r = savings_report(cat, tmp_path / "data")
    size = samples.video.stat().st_size
    assert r.by_cause == {"duplicates": 0, "smaller versions": size - 1000}
    assert r.before_bytes == size  # the copy added through the app is not counted again
    assert [(f.after_bytes, f.cause) for f in r.files] == [(1000, "smaller version")]


def test_a_recording_with_two_copies_counts_once_per_cause(cat, samples, tmp_path):
    videos = place_with(tmp_path / "videos", samples.video)
    scan_place(cat, videos, name="Recordings", kind="recording_platform")
    scan_place(cat, place_with(tmp_path / "home", samples.video), name="Personal drive", kind="personal_drive")
    processed(cat, videos / samples.video.name, package_bytes=1000)
    r = savings_report(cat, tmp_path / "data")
    size = samples.video.stat().st_size
    assert r.by_cause == {"duplicates": size, "smaller versions": size - 1000}
    assert r.after_bytes == 1000 + r.own_data_bytes


def test_no_package_no_smaller_version(cat, samples, tmp_path):
    folder = place_with(tmp_path / "videos", samples.video)
    scan_place(cat, folder, name="Recordings", kind="recording_platform")
    cat.delete_source(processed(cat, folder / samples.video.name))
    r = savings_report(cat, tmp_path / "data")
    assert r.by_cause["smaller versions"] == 0
    assert [(f.after_bytes, f.cause) for f in r.files] == [(samples.video.stat().st_size, "kept")]


def test_a_package_as_big_as_its_recording_saves_nothing(cat, tmp_path):
    recording_found(cat, tmp_path, state="active", package_bytes=5000)
    [saving] = savings_report(cat, tmp_path / "data").files
    assert (saving.after_bytes, saving.cause) == (5000, "kept")


def test_an_empty_catalogue_saves_nothing_without_error(cat, tmp_path):
    r = savings_report(cat, tmp_path / "data")
    assert (r.before_bytes, r.saved_share, r.files) == (0, 0.0, [])
    assert r.by_cause == {"duplicates": 0, "smaller versions": 0}
    assert r.own_data_bytes == cat.own_table_bytes() and r.after_bytes == r.own_data_bytes  # no data folder yet


def test_files_added_through_the_app_are_not_storage(cat, samples, tmp_path):
    add_pdf(cat, samples.pdf)
    r = savings_report(cat, tmp_path / "data")
    assert r.before_bytes == 0 and r.files == []


def test_a_file_that_cannot_be_read_still_takes_its_space(cat, samples, locked_pdf, tmp_path):
    scan_place(cat, place_with(tmp_path / "team", samples.pdf, locked_pdf), name="Team site", kind="shared_site")
    r = savings_report(cat, tmp_path / "data")
    locked_size = locked_pdf.stat().st_size
    assert r.before_bytes == samples.pdf.stat().st_size + locked_size
    [locked] = [f for f in r.files if f.path.name == locked_pdf.name]
    assert (locked.before_bytes, locked.after_bytes, locked.cause) == (locked_size, locked_size, "kept")


def test_a_file_that_cannot_be_read_is_never_counted_as_its_smaller_version(cat, tmp_path):
    recording_found(cat, tmp_path, state="unreadable", package_bytes=1000)  # its folder can no longer be opened
    [saving] = savings_report(cat, tmp_path / "data").files
    assert (saving.after_bytes, saving.cause) == (5000, "kept")


def test_a_copy_that_cannot_be_read_is_never_a_duplicate(cat, samples, tmp_path):
    home = place_with(tmp_path / "home", samples.pdf_copy)
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    cat.connection.execute("UPDATE files SET state = 'unreadable', note = %s WHERE path = %s",
                           (BEHIND_A_FOLDER, str((home / "Roadmap (1).pdf").resolve())))  # its content is kept
    r = savings_report(cat, tmp_path / "data")
    assert [(f.place_name, f.cause) for f in r.files] == [("Personal drive", "kept"), ("Team site", "kept")]
    assert r.by_cause["duplicates"] == 0


def test_an_empty_file_is_listed_and_takes_nothing(cat, tmp_path):
    folder = place_with(tmp_path / "team", notes="minutes")
    (folder / "empty.txt").touch()
    scan_place(cat, folder, name="Team site")
    r = savings_report(cat, tmp_path / "data")
    assert r.before_bytes == 7
    assert [(f.path.name, f.before_bytes, f.after_bytes, f.cause) for f in r.files] == [
        ("empty.txt", 0, 0, "kept"), ("notes.txt", 7, 7, "kept")]


def test_removed_and_binned_files_do_not_count(cat, tmp_path):
    inventory = Inventory(cat)
    place = inventory.ensure_place("Team site", "shared_site", tmp_path)
    for name, state in (("old.txt", "removed"), ("bin.txt", "binned")):
        inventory.record_file(place, tmp_path / name, size_bytes=5, created_at=None, modified_at=None, owner="anna",
                              state=state)
    r = savings_report(cat, tmp_path / "data")
    assert (r.before_bytes, r.files) == (0, [])


def test_a_copy_deleted_since_the_last_scan_leaves_the_savings(cat, samples, tmp_path):
    home = place_with(tmp_path / "home", samples.pdf_copy)
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    (home / "Roadmap (1).pdf").unlink()
    scan_place(cat, home, name="Personal drive")
    r = savings_report(cat, tmp_path / "data")
    assert (r.before_bytes, r.by_cause["duplicates"]) == (samples.pdf.stat().st_size, 0)
    assert [(f.place_name, f.cause) for f in r.files] == [("Team site", "kept")]


def test_own_data_is_the_slides_thumbnails_and_pages_with_the_tables(cat, tmp_path):
    data = tmp_path / "data"
    for name, size in (("slides/7.png", 300), ("slides/old/8.png", 20), ("thumbnails/3-1500.webp", 4000),
                       ("pages/12.png", 5000), ("out/Kick off.slim/manifest.json", 999), ("work/3/audio.wav", 999),
                       ("uploads/a.pdf", 999)):
        (data / name).parent.mkdir(parents=True, exist_ok=True)
        (data / name).write_bytes(bytes(size))
    (data / "slides" / "9.png").symlink_to(data / "uploads" / "a.pdf")  # a link is not a file of its own
    assert savings_report(cat, data).own_data_bytes == 9320 + cat.own_table_bytes()


def test_a_picture_deleted_during_the_count_counts_nothing(cat, tmp_path, monkeypatch):
    slides = tmp_path / "data" / "slides"
    slides.mkdir(parents=True)
    (slides / "7.png").write_bytes(bytes(300))
    real_walk = Path.walk

    def walk_listing_a_picture_deleted_since(self, *args, **kwargs):
        for parent, folders, names in real_walk(self, *args, **kwargs):
            yield parent, folders, [*names, "8.png"]  # listed, then deleted before it was looked at

    monkeypatch.setattr(Path, "walk", walk_listing_a_picture_deleted_since)
    assert savings_report(cat, tmp_path / "data").own_data_bytes == 300 + cat.own_table_bytes()


def test_package_sizes_are_read_once_not_for_each_file(cat, tmp_path, monkeypatch):  # 38,000 files took 8 s
    recording_found(cat, tmp_path / "recordings", state="active", package_bytes=1000)
    monkeypatch.setattr(type(cat), "package_of", lambda *a: pytest.fail("a query for each file"))
    assert savings_report(cat, tmp_path / "data").by_cause["smaller versions"] == 4000
