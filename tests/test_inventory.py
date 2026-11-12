from pathlib import Path

import pytest

from slimstore.catalogue import APP_PLACE
from slimstore.inventory import (Inventory, PlaceNameTakenError, PlaceRefused, ReservedPlaceNameError,
                                 UnknownPlaceError)


def test_a_place_name_scans_one_folder(cat, tmp_path):
    inventory = Inventory(cat)
    team = inventory.ensure_place("Team", "shared_site", tmp_path / "a")
    assert inventory.ensure_place("Team", "shared_site", tmp_path / "a") == team
    with pytest.raises(PlaceNameTakenError) as refused:
        inventory.ensure_place("Team", "shared_site", tmp_path / "b")
    assert isinstance(refused.value, PlaceRefused)
    assert str(refused.value) == f"a place called 'Team' already scans {(tmp_path / 'a').resolve()}"


def test_a_place_keeps_its_kind_unless_one_is_given(cat, tmp_path):
    inventory = Inventory(cat)
    team = inventory.ensure_place("Team", None, tmp_path)

    def kind():
        return cat.connection.execute("SELECT kind FROM places WHERE id = %s", (team,)).fetchone()[0]

    assert kind() == "folder"
    assert inventory.ensure_place("Team", "shared_site", tmp_path) == team and kind() == "shared_site"
    assert inventory.ensure_place("Team", None, tmp_path) == team and kind() == "shared_site"


def test_the_files_under_a_folder_are_those_inside_it(cat, tmp_path):
    inventory = Inventory(cat)
    place = inventory.ensure_place("Team", None, tmp_path)
    for name in ("sub", "sub/a.txt", "sub/deeper/b.txt", "sub2/c.txt", "d.txt"):
        inventory.record_file(place, tmp_path / name, size_bytes=1, created_at=None, modified_at=None, owner="anna",
                              state="active")
    assert [f.path for f in inventory.files_under(place, tmp_path / "sub", ("active",))] == [
        tmp_path / "sub" / "a.txt", tmp_path / "sub" / "deeper" / "b.txt"]
    assert inventory.files_under(place, tmp_path / "sub", ("removed",)) == []


def test_the_app_place_is_kept_for_the_app(cat, tmp_path):
    inventory = Inventory(cat)
    with pytest.raises(ReservedPlaceNameError, match="choose another name"):
        inventory.ensure_place(APP_PLACE, "folder", tmp_path)
    with pytest.raises(ValueError, match="not 'app'"):
        inventory.ensure_place("Mine", "app", tmp_path)
    assert cat.connection.execute("SELECT count(*) FROM places").fetchone()[0] == 0


def test_files_never_lists_those_added_in_the_app(cat):
    cat.add_source("pdf", Path("/t/x.pdf"), 10, "ab" * 32)
    assert Inventory(cat).files(("active", "binned", "removed", "empty", "unreadable")) == []


def test_places_are_the_scanned_ones_by_name_never_the_apps(cat, tmp_path):
    cat.add_source("pdf", Path("/t/x.pdf"), 10, "ab" * 32)  # makes the app's place
    inventory = Inventory(cat)
    inventory.ensure_place("Team site", "shared_site", tmp_path / "team")
    inventory.ensure_place("Personal drive", None, tmp_path / "home")
    assert cat.connection.execute("SELECT count(*) FROM places WHERE kind = 'app'").fetchone()[0] == 1
    assert inventory.places() == [("Personal drive", "folder"), ("Team site", "shared_site")]


def test_the_end_of_a_scan_counts_each_missing_file_once(cat, tmp_path):
    inventory = Inventory(cat)
    place = inventory.ensure_place("Team", "folder", tmp_path)
    for name in ("a.txt", "b.txt"):
        inventory.record_file(place, tmp_path / name, size_bytes=1, created_at=None, modified_at=None, owner="anna",
                              state="active")
    assert inventory.mark_missing(place, {tmp_path / "a.txt"}) == 1
    assert inventory.mark_missing(place, {tmp_path / "a.txt"}) == 0
    assert (inventory.known_file(place, tmp_path / "a.txt").state,
            inventory.known_file(place, tmp_path / "b.txt").state) == ("active", "removed")
    assert cat.connection.execute("SELECT scanned_at FROM places WHERE id = %s", (place,)).fetchone()[0] is not None


def test_forgetting_a_place_removes_its_rows_and_nothing_else(cat, tmp_path):
    cat.add_source("pdf", Path("/t/x.pdf"), 10, "ab" * 32)  # makes the app's place
    inventory = Inventory(cat)
    place = inventory.ensure_place("Team", "folder", tmp_path)
    content = inventory.upsert_content("cd" * 32, "other", 5)
    for name, state in (("a.txt", "active"), ("b.txt", "removed")):
        inventory.record_file(place, tmp_path / name, size_bytes=5, created_at=None, modified_at=None, owner="anna",
                              state=state, content_id=content)
    assert inventory.forget_place("Team") == 2
    assert (inventory.places(), inventory.files(("active", "removed"))) == ([], [])
    assert cat.connection.execute("SELECT count(*) FROM contents").fetchone()[0] == 2  # left behind, harmless
    for name in ("Team", APP_PLACE):  # the app's place is not a scanned place
        with pytest.raises(UnknownPlaceError, match=f"^no place called '{name}'$"):
            inventory.forget_place(name)
    assert cat.connection.execute("SELECT count(*) FROM places WHERE kind = 'app'").fetchone()[0] == 1


def test_a_content_found_again_keeps_its_id_and_kind(cat):
    rec = cat.add_source("recording", Path("/t/r.mp4"), 10, "ab" * 32)
    assert Inventory(cat).upsert_content("ab" * 32, "other", 10) == rec
    assert cat.source(rec).kind == "recording"
