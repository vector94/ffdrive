import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from cleanup_helpers import NOW
from conftest import place_with
from ffdrive.cleanup.marks import Marks
from ffdrive.storage.inventory import UnknownPlaceError
from ffdrive.storage.scan import scan_place
from ffdrive.storage.schedule import (
    Fullness,
    PlaceSchedule,
    ScheduleRefused,
    due_because,
    fullness,
    place_schedules,
    place_size,
    scan_due_places,
    set_schedule,
)
from ffdrive.web.scans import AutoScanRunner


def _schedule(
    *,
    root: Path = Path("/shares/team"),
    every_hours: int | None = None,
    size_limit_bytes: int | None = None,
    full_percent: int | None = None,
    scanned_at: datetime | None = NOW,
    measured_bytes: int | None = None,
    measured_at: datetime | None = None,
    last_auto_scan: str | None = None,
) -> PlaceSchedule:
    return PlaceSchedule(
        name="Team site",
        root=root,
        scan_every_hours=every_hours,
        size_limit_bytes=size_limit_bytes,
        scan_when_full_percent=full_percent,
        scanned_at=scanned_at,
        measured_bytes=measured_bytes,
        measured_at=measured_at,
        last_auto_scan=last_auto_scan,
    )


def test_a_timed_scan_is_due_once_its_hours_have_passed():
    sched_24 = _schedule(every_hours=24, scanned_at=NOW)
    assert due_because(sched_24, NOW + timedelta(hours=23), None) is None
    assert due_because(sched_24, NOW + timedelta(hours=24), None) == "its timed scan every day was due"
    assert due_because(_schedule(every_hours=24, scanned_at=None), NOW, None) == "its timed scan every day was due"
    assert (
        due_because(_schedule(every_hours=6, scanned_at=NOW), NOW + timedelta(hours=6), None)
        == "its timed scan every 6 hours was due"
    )


def test_a_place_past_its_share_of_its_own_limit_is_due_but_at_most_hourly():
    sched = _schedule(size_limit_bytes=1000, full_percent=90, measured_bytes=950, measured_at=NOW, scanned_at=NOW)
    full = fullness(sched)
    assert full == Fullness(95.0, "95% of its 1.0 KB limit")
    assert due_because(sched, NOW + timedelta(minutes=30), full) is None
    assert (
        due_because(sched, NOW + timedelta(minutes=61), full)
        == "it was at 95% of its 1.0 KB limit, past 90%"
    )

    unmeasured = _schedule(size_limit_bytes=1000, full_percent=90, measured_bytes=None, scanned_at=None)
    assert fullness(unmeasured) is None
    assert due_because(unmeasured, NOW, fullness(unmeasured)) is None


def test_without_a_limit_the_drive_counts(monkeypatch, tmp_path):
    class FakeUsage:
        total = 100
        used = 91
        free = 9

    monkeypatch.setattr("ffdrive.storage.schedule.shutil.disk_usage", lambda _root: FakeUsage())
    assert fullness(_schedule(root=tmp_path)) == Fullness(91.0, "91% of its drive")
    assert fullness(_schedule(root=tmp_path / "missing")) is None


def test_place_size_adds_up_the_files_as_a_scan_sees_them(tmp_path):
    (tmp_path / "a").write_bytes(b"123")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b").write_bytes(b"12345")
    (tmp_path / ".hidden").write_bytes(b"1234567")
    (tmp_path / "link").symlink_to(tmp_path / "a")
    assert place_size(tmp_path) == 8


def test_set_schedule_refuses_bad_values_and_unknown_places(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    (team / "note.txt").write_bytes(b"hello")
    scan_place(cat, team, name="Team site", kind="shared_site")

    with pytest.raises(ScheduleRefused, match=r"^a timed scan needs at least 1 hour between scans$"):
        set_schedule(cat, "Team site", every_hours=0, size_limit_bytes=None, full_percent=None)
    for bad_share in (0, 100):
        with pytest.raises(ScheduleRefused, match=r"^a place counts as full from 1% to 99%$"):
            set_schedule(cat, "Team site", every_hours=None, size_limit_bytes=None, full_percent=bad_share)
    with pytest.raises(ScheduleRefused, match=r"^a storage limit is at least 1 byte$"):
        set_schedule(cat, "Team site", every_hours=None, size_limit_bytes=0, full_percent=None)
    with pytest.raises(UnknownPlaceError):
        set_schedule(cat, "Missing place", every_hours=12, size_limit_bytes=None, full_percent=None)

    saved = set_schedule(cat, "Team site", every_hours=12, size_limit_bytes=1000, full_percent=80)
    assert (saved.scan_every_hours, saved.size_limit_bytes, saved.scan_when_full_percent) == (12, 1000, 80)
    assert saved.measured_bytes == 5
    assert saved.measured_at is not None


def test_scan_due_places_scans_refreshes_and_notes_why(cat, samples, tmp_path):
    now = datetime.now(UTC)
    team = place_with(tmp_path / "team", samples.pdf, samples.pdf_copy)
    scan_place(cat, team, name="Team site", kind="shared_site")
    set_schedule(cat, "Team site", every_hours=1, size_limit_bytes=None, full_percent=None)
    cat.connection.execute(
        "UPDATE places SET scanned_at = %s WHERE name = 'Team site'",
        (now - timedelta(hours=2),),
    )

    notes = scan_due_places(cat, now)
    assert len(notes) == 1
    name, note = notes[0]
    assert name == "Team site"
    assert note.endswith(": scanned because its timed scan every hour was due: 2 files, 0 new, 0 changed, 0 removed, "
                         "0 not saved since the last scan and not read again")
    assert len(Marks(cat).all(("proposed",))) == 1
    assert place_schedules(cat)[0].last_auto_scan == note


def test_the_runner_scans_nothing_while_processing_runs(db, cat, samples, tmp_path):
    now = datetime.now(UTC)
    team = place_with(tmp_path / "team", samples.pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    set_schedule(cat, "Team site", every_hours=1, size_limit_bytes=None, full_percent=None)
    cat.connection.execute(
        "UPDATE places SET scanned_at = %s WHERE name = 'Team site'",
        (now - timedelta(hours=2),),
    )

    AutoScanRunner(db, 3600, may_scan=lambda: False).run_once()
    assert place_schedules(cat)[0].last_auto_scan is None

    AutoScanRunner(db, 3600, may_scan=lambda: True).run_once()
    assert place_schedules(cat)[0].last_auto_scan is not None
