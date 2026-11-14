import os
import zipfile
from datetime import timedelta

import pytest

from chaptered import chapters, deck, markdown, picture, prose
from cleanup_helpers import NOW
from ffdrive.cleanup.carry import approve, run_due
from ffdrive.cleanup.precise import put_back
from ffdrive.cleanup.propose import refresh_proposals
from ffdrive.storage.chapters import units_of
from ffdrive.cleanup.store import chunk_ok, prepare, put_chunk
from ffdrive.cleanup.compressed import compressed_in, remove_compressed, stored_chunks
from ffdrive.cleanup.marks import Marks
from ffdrive.storage.inventory import Inventory
from ffdrive.extraction.chapters import CannotSplit, split
from ffdrive.extraction.preview import extracted_file
from ffdrive.extraction.rebuilt import prune_rebuilt
from ffdrive.reconstruct.reconstruct import chunk_path
from ffdrive.storage.savings import savings_report
from ffdrive.storage.scan import scan_place

OLD = (NOW - timedelta(days=700)).timestamp()


def _place(tmp_path):
    """An archive with two old handbooks that share most chapters, two old decks that share slides, and one recent
    copy of the handbook's chapters, which is too new to compress."""
    place = tmp_path / "archive"
    place.mkdir()
    old = chapters(["Scope", "Roles", "Tools", "Safety", "Checks", "Handover"], [1, 2, 3, 4, 5, 6])
    markdown(place / "Handbook 2023.md", old)
    markdown(place / "Handbook 2024.md", old[:3] + [("Safety", prose(40, 7000))] + old[4:])
    pics = [picture(tmp_path / f"p{n}.png", n) for n in range(6)]
    deck(place / "Training 2023.pptx", [(f"Slide {n}", pics[n]) for n in range(5)])
    deck(place / "Training 2024.pptx", [(f"Slide {n}", pics[n]) for n in range(4)] + [("New", pics[5])])
    for path in place.iterdir():
        os.utime(path, (OLD, OLD))
    markdown(place / "Notes this year.md", old + [("This year", prose(50, 3000))])
    return place


def test_old_files_with_repeated_chapters_are_compressed_and_rebuilt_on_opening(cat, tmp_path):
    place = _place(tmp_path)
    originals = {path.name: path.read_bytes() for path in place.iterdir()}
    scan_place(cat, place, name="Archive")
    refresh_proposals(cat, NOW)
    marks = [m for m in Marks(cat).all(("proposed",)) if m.action == "compress"]
    assert sorted(m.path.name for m in marks) == ["Handbook 2023.md", "Handbook 2024.md", "Training 2023.pptx",
                                                  "Training 2024.pptx"]  # never the recent file
    handbook = next(m for m in marks if m.path.name == "Handbook 2023.md")
    assert handbook.reason.startswith("5 of its 6 chapters repeat in other files of Archive: “Scope”, “Roles”, "
                                      "“Tools” and 2 more; also in ")
    approve(cat, [m.id for m in marks], "anna", NOW)
    done = run_due(cat, tmp_path / "data", NOW + timedelta(days=30), "anna")
    assert [m.status for m in done] == ["done"] * 4, [m.outcome for m in done]
    assert {p.name for p in place.iterdir()} == {".ffdrive-store", "Notes this year.md", "Handbook 2023.md.ffpc",
                                                 "Handbook 2024.md.ffpc", "Training 2023.pptx.ffpc",
                                                 "Training 2024.pptx.ffpc"}
    assert (place / ".ffdrive-store" / "reconstruct.py").is_file()
    report = savings_report(cat, tmp_path / "data")
    assert report.by_cause["precise compression"] > 0

    scan_place(cat, place, name="Archive")  # by hand: every chunk read again; the files stay, compressed
    rows = {row.path.name: row for row in Inventory(cat).files(("compressed",))}
    assert sorted(rows) == ["Handbook 2023.md", "Handbook 2024.md", "Training 2023.pptx", "Training 2024.pptx"]
    assert all(kept.rebuild_problem is None for kept in compressed_in(cat))
    rebuilt = extracted_file(cat, rows["Handbook 2023.md"], tmp_path / "data")
    assert rebuilt.read_bytes() == originals["Handbook 2023.md"]

    handbook_units = {u.sha256 for units in units_of(cat, {rows["Handbook 2023.md"].content_id}).values()
                      for u in units}
    for name in ("Handbook 2023.md", "Handbook 2024.md"):
        put_back(cat, rows[name].id, "anna", NOW)
        assert (place / name).read_bytes() == originals[name] and not (place / f"{name}.ffpc").exists()
    left = stored_chunks(cat, Inventory(cat).place_ids()["Archive"])
    assert left and all(chunk_path(place / ".ffdrive-store", sha).is_file() for sha in left)  # the decks need them
    assert not left.keys() & handbook_units  # no flag file names the handbooks' chunks any more: deleted
    assert not any(chunk_path(place / ".ffdrive-store", sha).exists() for sha in handbook_units)


def _compressed(cat, tmp_path):
    place = _place(tmp_path)
    scan_place(cat, place, name="Archive")
    refresh_proposals(cat, NOW)
    marks = [m for m in Marks(cat).all(("proposed",)) if m.action == "compress"]
    approve(cat, [m.id for m in marks], "anna", NOW)
    run_due(cat, tmp_path / "data", NOW + timedelta(days=30), "anna")
    return place


def test_a_flag_file_behind_a_folder_that_cannot_be_opened_keeps_its_file_and_chunks(cat, tmp_path):
    place = _place(tmp_path)
    (place / "Old").mkdir()
    for name in ("Handbook 2023.md", "Handbook 2024.md"):
        (place / name).rename(place / "Old" / name)
    scan_place(cat, place, name="Archive")
    refresh_proposals(cat, NOW)
    approve(cat, [m.id for m in Marks(cat).all(("proposed",)) if m.action == "compress"], "anna", NOW)
    run_due(cat, tmp_path / "data", NOW + timedelta(days=30), "anna")
    chunks = stored_chunks(cat, Inventory(cat).place_ids()["Archive"])
    (place / "Old").chmod(0)
    try:
        scan_place(cat, place, name="Archive")
        run_due(cat, tmp_path / "data", NOW + timedelta(days=31), "anna")
        assert len(Inventory(cat).files(("compressed",))) == 4
        assert stored_chunks(cat, Inventory(cat).place_ids()["Archive"]) == chunks
        assert all(chunk_path(place / ".ffdrive-store", sha).is_file() for sha in chunks)
    finally:
        (place / "Old").chmod(0o755)


def test_the_original_back_in_its_place_retires_its_flag_file(cat, tmp_path):
    place = _compressed(cat, tmp_path)
    row = next(r for r in Inventory(cat).files(("compressed",)) if r.path.name == "Handbook 2023.md")
    extracted_file(cat, row, tmp_path / "data")  # a rebuilt copy, and a lock file beside it
    (place / "Handbook 2023.md").write_bytes(extracted_file(cat, row, tmp_path / "data").read_bytes())
    scan_place(cat, place, name="Archive")
    assert not (place / "Handbook 2023.md.ffpc").exists()
    assert Inventory(cat).file_by_id(row.id).state == "active"
    assert prune_rebuilt(tmp_path / "data", 10**9, now=NOW.timestamp() + 10**7) == 1  # the lock file is no copy


def test_a_run_that_stopped_after_placing_the_flag_file_is_finished(cat, tmp_path):
    place = _compressed(cat, tmp_path)
    row = next(r for r in Inventory(cat).files(("compressed",)) if r.path.name == "Handbook 2023.md")
    mark = next(m for m in Marks(cat).all(("done",)) if m.file_id == row.id)
    # the state a run leaves when it stops between placing the flag file and deleting the file: both on disk,
    # nothing recorded, the mark still approved
    row.path.write_bytes(extracted_file(cat, row, tmp_path / "data").read_bytes())
    remove_compressed(cat, row.id)
    Inventory(cat).set_compressed(row.id, False)
    Marks(cat).set_status(mark.id, "approved", "anna", due_at=NOW, finished_at=None, outcome=None)
    Marks(cat).note(mark.id, "started", "anna", {})
    [again] = run_due(cat, tmp_path / "data", NOW + timedelta(days=31), "anna")
    assert (again.status, not row.path.exists(), (place / "Handbook 2023.md.ffpc").is_file()) == ("done", True, True)
    assert Inventory(cat).file_by_id(row.id).state == "compressed"


def test_a_damaged_chunk_is_written_anew_when_a_file_needs_it(tmp_path):
    store = tmp_path / ".ffdrive-store"
    prepare(store)
    sha, _ = put_chunk(store, b"x" * 5000)
    chunk_path(store, sha).write_bytes(b"damaged")
    assert put_chunk(store, b"x" * 5000)[0] == sha and chunk_ok(store, sha, 5000, thorough=True)


def test_a_file_that_does_not_hold_together_cannot_be_split_and_says_why(tmp_path):
    deck_path = tmp_path / "Broken.pptx"
    with zipfile.ZipFile(deck_path, "w") as package:
        package.writestr("ppt/presentation.xml", '<p:presentation xmlns:p="http://schemas.openxmlformats.org/'
                         'presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/'
                         'relationships"><p:sldIdLst><p:sldId id="256" r:id="rId9"/></p:sldIdLst></p:presentation>')
    with pytest.raises(CannotSplit, match="does not hold together"):
        split(deck_path)
    notes = tmp_path / "Notes.md"
    notes.write_bytes(b"# One\r\r" + prose(1, 6000).encode() + b"\r# Two\r" + prose(2, 6000).encode())
    assert [c.title for c in split(notes).chapters] == ["One", "Two"]  # lines ending in CR alone


def test_a_damaged_chunk_shows_on_the_next_scan(cat, tmp_path):
    place = _compressed(cat, tmp_path)
    sha = next(iter(stored_chunks(cat, Inventory(cat).place_ids()["Archive"])))
    chunk_path(place / ".ffdrive-store", sha).write_bytes(b"damaged")
    scan_place(cat, place, name="Archive")
    assert any("missing or damaged" in (kept.rebuild_problem or "") for kept in compressed_in(cat))
    assert len(Inventory(cat).files(("compressed",))) == 4  # still there: shown, never removed
