import os
from datetime import UTC, datetime
from pathlib import Path

import pikepdf
from PIL import Image

from conftest import place_with
from ffdrive.storage.duplicates import KEEP_ORDER, find_duplicates
from ffdrive.storage.inventory import Inventory
from ffdrive.core.models import PLACE_KINDS
from ffdrive.processing.pdfs import add_pdf
from ffdrive.core.probe import sha256_of
from ffdrive.storage.scan import scan_place

NOV_2023 = 1_700_000_000  # seconds since 1970, for os.utime


def test_the_same_file_in_two_places_is_one_group_kept_on_the_team_site(cat, samples, tmp_path):
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    scan_place(cat, place_with(tmp_path / "home", samples.pdf_copy), name="Personal drive", kind="personal_drive")
    [group] = find_duplicates(cat)
    assert len(group.copies) == 2 and group.keep.place_name == "Team site"
    assert group.extra_bytes == samples.pdf.stat().st_size
    assert (group.copies[0], group.content_id, group.sha256, group.size_bytes) == (
        group.keep, group.keep.content_id, sha256_of(samples.pdf), samples.pdf.stat().st_size)


def test_empty_files_are_never_duplicates(cat, tmp_path):
    team, home = place_with(tmp_path / "team"), place_with(tmp_path / "home")
    (team / "notes.docx").touch()
    (home / "notes.docx").touch()
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    assert find_duplicates(cat) == []


def test_files_that_cannot_be_opened_are_never_duplicates(cat, locked_pdf, tmp_path):
    scan_place(cat, place_with(tmp_path / "team", locked_pdf), name="Team site", kind="shared_site")
    scan_place(cat, place_with(tmp_path / "home", locked_pdf), name="Personal drive", kind="personal_drive")
    assert find_duplicates(cat) == []


def test_files_whose_content_is_not_known_are_never_duplicates(cat, tmp_path):
    inventory = Inventory(cat)
    place = inventory.ensure_place("Team site", "shared_site", tmp_path)
    for name in ("a.txt", "b.txt"):
        inventory.record_file(place, tmp_path / name, size_bytes=5, created_at=None, modified_at=None, owner="anna",
                              state="active")
    assert find_duplicates(cat) == []


def test_removed_files_do_not_count(cat, samples, tmp_path):
    home = place_with(tmp_path / "home", samples.pdf_copy)
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    assert len(find_duplicates(cat)) == 1
    (home / "Roadmap (1).pdf").unlink()
    scan_place(cat, home, name="Personal drive")
    assert find_duplicates(cat) == []


def test_a_file_added_through_the_app_is_not_a_duplicate(cat, samples, tmp_path):
    add_pdf(cat, samples.pdf)
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    assert find_duplicates(cat) == []


def test_the_older_copy_is_kept_between_places_of_the_same_kind(cat, samples, tmp_path):
    newer = place_with(tmp_path / "a", samples.pdf)
    older = place_with(tmp_path / "b", samples.pdf_copy)  # a longer path, found second: only its age keeps it
    os.utime(older / "Roadmap (1).pdf", (NOV_2023, NOV_2023))
    scan_place(cat, newer, name="Archive", kind="folder")
    scan_place(cat, older, name="Old archive", kind="folder")
    [group] = find_duplicates(cat)
    assert group.keep.place_name == "Old archive"
    assert [copy.place_name for copy in group.copies] == ["Old archive", "Archive"]


def test_copies_of_the_same_age_keep_the_shortest_path_then_the_one_found_first(cat, samples, tmp_path):
    a = place_with(tmp_path / "a", samples.pdf, samples.pdf_copy)
    b = place_with(tmp_path / "b", samples.pdf)
    for copy in (a / "Roadmap.pdf", a / "Roadmap (1).pdf", b / "Roadmap.pdf"):
        os.utime(copy, (NOV_2023, NOV_2023))
    scan_place(cat, b, name="B", kind="folder")  # scanned first, so its copy has the lowest file id
    scan_place(cat, a, name="A", kind="folder")  # "Roadmap (1).pdf" is found before "Roadmap.pdf"
    [group] = find_duplicates(cat)
    assert [(copy.place_name, copy.path.name) for copy in group.copies] == [
        ("B", "Roadmap.pdf"), ("A", "Roadmap.pdf"), ("A", "Roadmap (1).pdf")]
    assert group.extra_bytes == 2 * samples.pdf.stat().st_size


def test_a_copy_whose_date_is_not_known_is_never_taken_for_the_oldest(cat, tmp_path):
    inventory = Inventory(cat)
    content = inventory.upsert_content("ab" * 32, "other", 5)
    place = inventory.ensure_place("Team site", "shared_site", tmp_path)
    for name, modified_at in (("a.txt", None), ("b.txt", datetime(2026, 1, 1, tzinfo=UTC))):
        inventory.record_file(place, tmp_path / name, size_bytes=5, created_at=None, modified_at=modified_at,
                              owner="anna", state="active", content_id=content)
    [group] = find_duplicates(cat)
    assert group.keep.path.name == "b.txt"


def test_the_largest_extra_size_comes_first_then_the_content_found_first(cat, tmp_path):
    team, archive = tmp_path / "team", tmp_path / "archive"
    texts = {team: {"a.txt": "small", "b.txt": "other", "c.txt": "the largest"},
             archive: {"x.txt": "other", "y.txt": "small", "z.txt": "the largest"}}
    for folder, files in texts.items():
        folder.mkdir()
        for name, text in files.items():
            (folder / name).write_text(text)
    scan_place(cat, team, name="Team site", kind="shared_site")  # found first: "small" gets the lowest content id
    scan_place(cat, archive, name="Archive", kind="folder")  # listed first, with "other" before "small"
    assert [(group.keep.path.name, group.extra_bytes) for group in find_duplicates(cat)] == [
        ("c.txt", 11), ("a.txt", 5), ("b.txt", 5)]


def test_every_kind_of_place_has_its_turn_in_the_keep_order():
    assert sorted(KEEP_ORDER) == sorted(PLACE_KINDS)


def saved_again(src: Path, dst: Path) -> Path:
    """The same PDF saved again; only its change date and the program that saved it differ."""
    with pikepdf.open(src) as pdf:
        pdf.docinfo["/ModDate"] = "D:20301231235959"
        pdf.docinfo["/Producer"] = "Another program"
        pdf.save(dst)
    return dst


def test_byte_copies_are_one_group_of_the_same_bytes(cat, samples, tmp_path):
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    scan_place(cat, place_with(tmp_path / "home", samples.pdf_copy), name="Personal drive", kind="personal_drive")
    [group] = find_duplicates(cat)
    assert (group.match, group.differs_in) == ("same bytes", [])


def test_a_copy_saved_again_with_new_dates_is_a_duplicate_that_says_what_differs(cat, samples, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    again = saved_again(samples.pdf, home / "Roadmap saved again.pdf")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    [group] = find_duplicates(cat)
    assert (group.match, group.differs_in) == ("same content", ["ModDate", "Producer"])
    assert [(c.place_name, c.path.name) for c in group.copies] == [("Team site", "Roadmap.pdf"),
                                                                   ("Personal drive", "Roadmap saved again.pdf")]
    assert (group.content_id, group.sha256, group.size_bytes) == (
        group.keep.content_id, sha256_of(samples.pdf), samples.pdf.stat().st_size)
    assert group.extra_bytes == again.stat().st_size != samples.pdf.stat().st_size


def test_copies_whose_content_cannot_be_read_are_still_matched_by_their_bytes(cat, documents, tmp_path):
    for folder in ("team", "home"):
        place_with(tmp_path / folder, documents.broken[".docx"])
    scan_place(cat, tmp_path / "team", name="Team site", kind="shared_site")
    scan_place(cat, tmp_path / "home", name="Personal drive", kind="personal_drive")
    [group] = find_duplicates(cat)
    assert (group.match, [c.state for c in group.copies]) == ("same bytes", ["active", "active"])
    assert group.keep.content_sha256 is None


def test_a_fingerprint_made_by_another_method_version_is_never_compared(cat, samples, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    saved_again(samples.pdf, home / "Roadmap saved again.pdf")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    cat.connection.execute("UPDATE contents SET content_method = 'pdf-objects-0' WHERE sha256 = %s",
                           (sha256_of(samples.pdf),))
    assert find_duplicates(cat) == []


def test_the_same_pixels_in_two_formats_are_not_a_duplicate(cat, documents, tmp_path):
    folder = tmp_path / "team"
    folder.mkdir()
    with Image.open(documents.files[".png"]) as picture:
        picture.save(folder / "chart.png", compress_level=1)
        picture.save(folder / "chart again.png", compress_level=9)
        picture.save(folder / "chart.bmp")
    scan_place(cat, folder, name="Team site", kind="shared_site")
    [group] = find_duplicates(cat)
    assert (group.match, sorted(c.path.name for c in group.copies)) == ("same content", ["chart again.png", "chart.png"])
