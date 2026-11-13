from __future__ import annotations

import pytest

from ffdrive.storage.browse import BrowseRefused, InspectedPath, browse_path, inspect_path


def test_browsing_lists_folders_then_files_by_name_and_leaves_hidden_ones_out(tmp_path):
    (tmp_path / "b").mkdir()
    (tmp_path / "A").mkdir()
    (tmp_path / "z.txt").write_text("abc", encoding="utf-8")
    (tmp_path / ".secret").write_text("hidden", encoding="utf-8")
    (tmp_path / ".cache").mkdir()

    listing = browse_path(str(tmp_path))
    assert [(e.name, e.kind, e.size_bytes) for e in listing.entries] == [
        ("A", "folder", None),
        ("b", "folder", None),
        ("z.txt", "file", 3),
    ]
    assert listing.path == tmp_path.resolve()
    assert listing.parent == tmp_path.resolve().parent
    assert listing.selected_file is None


def test_browsing_a_file_lists_its_folder_with_the_file_selected(tmp_path):
    file = tmp_path / "Report.pdf"
    file.write_bytes(b"%PDF-1.4")

    listing = browse_path(str(file))
    assert listing.path == tmp_path.resolve()
    assert listing.selected_file == file.resolve()


def test_browsing_nothing_starts_at_the_home_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert browse_path("").path == tmp_path.resolve()


def test_browsing_a_missing_path_is_refused(tmp_path):
    with pytest.raises(BrowseRefused, match="^no such file or folder: "):
        browse_path(str(tmp_path / "missing"))


def test_the_top_folder_has_no_parent():
    assert browse_path("/").parent is None


def test_inspecting_a_typed_path(tmp_path):
    report = tmp_path / "Report.pdf"
    report.write_bytes(b"%PDF-1.4")
    notes = tmp_path / "notes.xyz"
    notes.write_text("hello", encoding="utf-8")

    assert inspect_path(str(tmp_path)) == InspectedPath(True, "folder", tmp_path.resolve(), True)
    assert inspect_path(str(report)) == InspectedPath(True, "file", report.resolve(), True)
    assert inspect_path(str(notes)) == InspectedPath(True, "file", notes.resolve(), False)
    assert inspect_path(str(tmp_path / "missing")) == InspectedPath(False, None, None, False)
    assert inspect_path("") == InspectedPath(False, None, None, False)
