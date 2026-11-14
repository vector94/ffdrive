from pathlib import Path

import pikepdf
import pytest

from cleanup_helpers import NOW
from conftest import place_with
from ffdrive.cleanup.carry import approve, run_due
from ffdrive.cleanup.marks import Marks, Proposal
from ffdrive.cleanup.propose import refresh_proposals
from ffdrive.processing.documents import process_document
from ffdrive.storage.inventory import Inventory
from ffdrive.core.models import FileSaving, ScreenKind, SlideSpan
from ffdrive.processing.pdfs import add_pdf
from ffdrive.core.probe import sha256_of
from ffdrive.storage.savings import savings_report
from ffdrive.storage.scan import BEHIND_A_FOLDER, scan_place


def processed(cat, recording: Path, package_bytes: int = 1000) -> int:
    """What processing a recording leaves in the catalogue: its content, added for processing, with a package."""
    content = cat.add_source("recording", recording, recording.stat().st_size, sha256_of(recording))
    cat.set_package(content, recording.with_suffix(".ffdrive"), package_bytes)
    return content


def recording_found(cat, folder: Path, *, state: str, package_bytes: int) -> int:
    """A 5,000-byte recording found in a place, in this state, whose content has a package of this size; its id."""
    inventory = Inventory(cat)
    place = inventory.ensure_place("Recordings", "recording_platform", folder)
    content = inventory.upsert_content("ab" * 32, "recording", 5000)
    inventory.record_file(place, folder / "talk.mp4", size_bytes=5000, created_at=None, modified_at=None,
                          owner="anna", state=state, content_id=content)
    cat.set_package(content, folder / "talk.ffdrive", package_bytes)
    return content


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
    assert r.by_cause == {"duplicates": 0, "smaller versions": size - 1000, "precise compression": 0,
                          "repeated slides": 0}
    assert r.before_bytes == size  # the copy added through the app is not counted again
    assert [(f.after_bytes, f.cause) for f in r.files] == [(1000, "smaller version")]


def test_a_recording_with_two_copies_counts_once_per_cause(cat, samples, tmp_path):
    videos = place_with(tmp_path / "videos", samples.video)
    scan_place(cat, videos, name="Recordings", kind="recording_platform")
    scan_place(cat, place_with(tmp_path / "home", samples.video), name="Personal drive", kind="personal_drive")
    processed(cat, videos / samples.video.name, package_bytes=1000)
    r = savings_report(cat, tmp_path / "data")
    size = samples.video.stat().st_size
    assert r.by_cause == {"duplicates": size, "smaller versions": size - 1000, "precise compression": 0,
                          "repeated slides": 0}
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
    assert r.by_cause == {"duplicates": 0, "smaller versions": 0, "precise compression": 0, "repeated slides": 0}
    assert (r.own_data_bytes, r.after_bytes) == (0, 0)  # nothing scanned, so nothing of ffdrive's to weigh


def test_a_copy_with_the_same_content_but_new_dates_saves_its_own_size(cat, samples, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    with pikepdf.open(samples.pdf) as pdf:
        pdf.docinfo["/ModDate"] = "D:20301231235959"
        pdf.save(home / "Roadmap saved again.pdf")
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    again = (home / "Roadmap saved again.pdf").stat().st_size
    r = savings_report(cat, tmp_path / "data")
    assert r.by_cause["duplicates"] == again != samples.pdf.stat().st_size
    assert [(f.place_name, f.after_bytes, f.cause) for f in r.files] == [
        ("Personal drive", 0, "duplicate"), ("Team site", samples.pdf.stat().st_size, "kept")]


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


def test_own_data_is_what_serves_the_scanned_places_with_the_tables(cat, tmp_path):
    data = tmp_path / "data"

    def kept(name: str, size: int) -> Path:
        (data / name).parent.mkdir(parents=True, exist_ok=True)
        (data / name).write_bytes(bytes(size))
        return data / name

    folder = tmp_path / "recordings"
    talk = recording_found(cat, folder, state="active", package_bytes=1000)  # in a scanned place
    inventory = Inventory(cat)
    deck = inventory.upsert_content("ef" * 32, "pdf", 2639)
    inventory.record_file(inventory.ensure_place("Recordings", "recording_platform", folder), folder / "deck.pdf",
                          size_bytes=2639, created_at=None, modified_at=None, owner="anna", state="active",
                          content_id=deck)
    upload = cat.add_source("recording", tmp_path / "upload.mp4", 10, "cd" * 32)  # added in the app only
    quick_pdf = cat.add_source("pdf", tmp_path / "quick.pdf", 10, "34" * 32)
    cat.add_slide(talk, 1, "Agenda", image_path=kept("slides/1.webp", 300))  # first shown by the scanned talk
    cat.add_slide(upload, 2, "Other", image_path=kept("slides/2.webp", 20))  # only the upload's: left out
    shared = cat.add_slide(upload, 3, "Shared", image_path=kept("slides/3.webp", 5))  # the talk shows it too
    page = cat.add_slide(quick_pdf, 4, "Roadmap", page_number=1)  # a page of an added PDF that the talk shows
    cat.add_span(talk, SlideSpan(None, ScreenKind.SPEAKER_ONLY, 0, 5, thumbnail=kept("thumbnails/9-0.webp", 4000)))
    cat.add_span(talk, SlideSpan(shared, ScreenKind.SLIDE, 5, 10))
    cat.add_span(talk, SlideSpan(page, ScreenKind.SLIDE, 10, 15))
    kept(f"pages/{'ef' * 32}-1.png", 5000)  # a page of the scanned deck
    kept(f"pages/{'34' * 32}-1.png", 70)  # the added PDF's page the talk shows
    kept(f"pages/{'12' * 32}-1.png", 999)  # a page of a PDF nothing scanned shows: left out
    for name in ("out/Kick off.ffdrive/manifest.json", "work/3/audio.wav", "uploads/a.pdf"):
        kept(name, 999)  # packages count as each file's "after"; work files and uploads are not kept data
    assert savings_report(cat, data).own_data_bytes == 300 + 5 + 4000 + 5000 + 70 + cat.own_table_bytes()


def test_a_picture_the_catalogue_names_but_which_is_gone_counts_nothing(cat, tmp_path):
    talk = recording_found(cat, tmp_path / "recordings", state="active", package_bytes=1000)
    cat.add_slide(talk, 1, "Agenda", image_path=tmp_path / "data" / "slides" / "1.webp")  # deleted since
    assert savings_report(cat, tmp_path / "data").own_data_bytes == cat.own_table_bytes()


def test_a_scanned_documents_package_and_figures_are_own_data_and_never_its_smaller_version(cat, documents, tmp_path):
    data = tmp_path / "data"
    team = place_with(tmp_path / "team", documents.files[".docx"])
    scan_place(cat, team, name="Team site", kind="shared_site")
    report = process_document(team / "Report.docx", catalogue=cat, data_dir=data, out_dir=data / "out")
    [figure] = cat.figures_of(cat.find_source_by_sha256(sha256_of(documents.files[".docx"])))
    pages = sum(p.stat().st_size for p in (data / "pages").iterdir())  # drawn while LibreOffice converted it
    r = savings_report(cat, data)
    [saving] = r.files
    assert (saving.after_bytes, saving.cause) == (saving.before_bytes, "kept")  # the document itself stays
    assert r.by_cause["smaller versions"] == 0
    assert r.own_data_bytes == (report.package.after_bytes + figure.image_path.stat().st_size + pages
                                + cat.own_table_bytes())


def test_package_sizes_are_read_once_not_for_each_file(cat, tmp_path, monkeypatch):  # 38,000 files took 8 s
    recording_found(cat, tmp_path / "recordings", state="active", package_bytes=1000)
    monkeypatch.setattr(type(cat), "package_of", lambda *a: pytest.fail("a query for each file"))
    assert savings_report(cat, tmp_path / "data").by_cause["smaller versions"] == 4000


def test_scenarios_are_monotonic_and_preserve_baseline_after_binning_and_purging(cat, samples, tmp_path):
    from datetime import UTC, datetime, timedelta

    from ffdrive.cleanup.bin import purge_due
    from ffdrive.cleanup.carry import approve, run_due
    from ffdrive.cleanup.marks import Marks
    from ffdrive.cleanup.propose import refresh_proposals

    now = datetime(2026, 11, 13, 10, 0, tzinfo=UTC)
    team = place_with(tmp_path / "team", samples.pdf, samples.video)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    processed(cat, team / samples.video.name, package_bytes=500)

    before_cleanup = savings_report(cat, tmp_path / "data")
    assert [s.key for s in before_cleanup.scenarios] == ["duplicates_only", "balanced", "maximum"]
    s1, s2, s3 = before_cleanup.scenarios
    assert 0 < s1.saved_bytes <= s2.saved_bytes <= s3.saved_bytes
    baseline = s1.before_bytes

    refresh_proposals(cat, now)
    copy_mark = next(m for m in Marks(cat).all(("proposed",)) if m.action == "delete")
    approve(cat, [copy_mark.id], "anna", now, due_at=now)
    run_due(cat, tmp_path / "data", now, "anna")

    while_binned = savings_report(cat, tmp_path / "data")
    assert while_binned.bin_bytes == samples.pdf_copy.stat().st_size
    assert while_binned.cleaned_in_bin_freed_bytes == samples.pdf_copy.stat().st_size
    assert while_binned.scenarios[0].before_bytes == baseline
    assert while_binned.scenarios[0].saved_bytes == s1.saved_bytes

    purge_due(cat, now + timedelta(days=31), "anna")
    after_purge = savings_report(cat, tmp_path / "data")
    assert after_purge.bin_bytes == 0 and after_purge.purged_bytes == samples.pdf_copy.stat().st_size
    assert after_purge.scenarios[0].saved_bytes == s1.saved_bytes


def test_compute_cost_tracks_measured_processing_runs_vs_storage_saved(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.video)
    scan_place(cat, team, name="Recordings", kind="recording_platform")
    cid = processed(cat, team / samples.video.name, package_bytes=500)
    cat.connection.execute(
        "INSERT INTO process_log (content_id, run_id, at, step, event, message) VALUES "
        "(%s, 'r1', '2026-11-13T10:00:00Z', 'speech', 'start', 'started'), "
        "(%s, 'r1', '2026-11-13T10:00:12Z', 'package', 'done', 'finished')",
        (cid, cid),
    )
    r = savings_report(cat, tmp_path / "data")
    assert r.compute.processed_files == 1
    assert r.compute.processing_seconds == pytest.approx(12.0)
    assert r.compute.annual_storage_saved_eur >= 0.0


# --- what has really been freed, and what clean-up's open proposals could free --------------------------------------

def test_nothing_is_freed_until_clean_up_carries_out_a_proposal(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    refresh_proposals(cat, NOW)
    copy = samples.pdf_copy.stat().st_size
    report = savings_report(cat, tmp_path / "data")
    assert (report.freed_bytes, report.would_free_bytes, report.would_free_estimated, report.open_proposals) == (
        0, copy, False, 1)
    [mark] = Marks(cat).all(("proposed",))
    approve(cat, [mark.id], "anna", NOW, due_at=NOW)
    assert savings_report(cat, tmp_path / "data").open_proposals == 1  # approved, not yet carried out: still open
    run_due(cat, tmp_path / "data", NOW, "anna")
    report = savings_report(cat, tmp_path / "data")
    assert (report.freed_bytes, report.would_free_bytes, report.open_proposals) == (copy, 0, 0)


def test_an_estimate_among_the_open_proposals_is_said(cat, samples, tmp_path):
    scan_place(cat, place_with(tmp_path / "team", samples.pdf), name="Team site", kind="shared_site")
    [row] = Inventory(cat).files(("active",))
    Marks(cat).add(Proposal(row.id, row.path, row.place_name, row.sha256, row.size_bytes, "downgrade", "C", None,
                            None, None, "large", "large and seldom used", "a smaller copy", 1000, True), "ffdrive")
    report = savings_report(cat, tmp_path / "data")
    assert (report.would_free_bytes, report.would_free_estimated, report.open_proposals) == (1000, True, 1)
