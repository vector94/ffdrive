from datetime import UTC, datetime, timedelta

import pytest

from cleanup_helpers import NOW, aged
from conftest import place_with
from ffdrive.processing.pdfs import add_pdf
from ffdrive.storage.importance import (
    AccessLogImport,
    AccessLogRefused,
    import_access_log,
    importance_of,
    record_opening,
    update_importance,
)
from ffdrive.storage.inventory import Inventory
from ffdrive.storage.scan import scan_place


def test_importance_halves_every_180_days_and_three_recent_openings_count_as_half():
    assert importance_of(None, 0, NOW) is None
    assert importance_of(NOW, 0, NOW) == 1.0
    assert importance_of(NOW - timedelta(days=180), 0, NOW) == pytest.approx(0.5)
    assert importance_of(NOW - timedelta(days=3650), 3, NOW) == pytest.approx(0.5, abs=1e-3)
    assert importance_of(NOW + timedelta(days=5), 0, NOW) == 1.0


def test_update_importance_rates_scanned_files_and_leaves_the_apps_own_alone(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    aged(team / "Roadmap.pdf")
    scan_place(cat, team, name="Team site", kind="shared_site")
    add_pdf(cat, samples.pdf)

    assert update_importance(cat, NOW) == 1
    [scanned] = Inventory(cat).files(("active",))
    assert scanned.importance == pytest.approx(importance_of(scanned.modified_at, 0, NOW))

    app_importance = cat.connection.execute(
        "SELECT f.importance FROM files f JOIN places p ON p.id = f.place_id WHERE p.kind = 'app'"
    ).fetchall()
    assert app_importance == [(None,)]

    assert update_importance(cat, NOW) == 0


def test_openings_from_the_last_three_weeks_count_and_older_ones_do_not(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    aged(team / "Roadmap.pdf")
    scan_place(cat, team, name="Team site", kind="shared_site")
    scanned_path = str((team / "Roadmap.pdf").resolve())

    lines = ["path,time\n"]
    for i in range(3):
        lines.append(f"{scanned_path},{(NOW - timedelta(days=2, hours=i)).isoformat()}\n")
    for i in range(3):
        lines.append(f"{scanned_path},{(NOW - timedelta(days=30, hours=i)).isoformat()}\n")
    import_access_log(cat, lines)

    update_importance(cat, NOW)
    [row] = Inventory(cat).files(("active",))
    assert row.importance == pytest.approx(importance_of(row.modified_at, 3, NOW))


def test_opening_an_item_counts_once_in_ten_minutes_for_its_scanned_copies(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    add_pdf(cat, samples.pdf)
    [row] = Inventory(cat).files(("active",))
    assert row.content_id is not None

    assert record_opening(cat, row.content_id, NOW) == 1
    assert record_opening(cat, row.content_id, NOW + timedelta(minutes=5)) == 0
    assert record_opening(cat, row.content_id, NOW + timedelta(minutes=11)) == 1

    app_openings = cat.connection.execute(
        "SELECT count(*) FROM file_openings o JOIN files f ON f.id = o.file_id "
        "JOIN places p ON p.id = f.place_id WHERE p.kind = 'app'"
    ).fetchone()[0]
    assert app_openings == 0


def test_an_access_log_records_known_files_and_counts_the_rest(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scanned_path = str((team / "Roadmap.pdf").resolve())

    report = import_access_log(
        cat,
        [
            "path,time,user\n",
            f"{scanned_path},2026-11-10T09:00:00Z,anna\n",
            f"{scanned_path},2026-11-11T09:00:00Z,erik\n",
            "/elsewhere/x.pdf,2026-11-11T10:00:00Z,anna\n",
        ],
    )
    assert report == AccessLogImport(3, 2, 0, 1, ["/elsewhere/x.pdf"])
    assert (
        report.summary()
        == "Read 3 lines: 2 openings recorded, 0 already known, 1 for files not scanned, such as /elsewhere/x.pdf."
    )


def test_a_refused_log_records_nothing_and_a_repeated_log_adds_nothing(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    scan_place(cat, team, name="Team site", kind="shared_site")
    scanned_path = str((team / "Roadmap.pdf").resolve())

    with pytest.raises(
        AccessLogRefused,
        match=r"^the log needs a first line naming its columns, with path and time; user may be there too$",
    ):
        import_access_log(cat, ["foo,bar\n"])

    with pytest.raises(
        AccessLogRefused,
        match=r"^line 3: the time 2026-11-10T10:00:00 has no time zone, such as Z or \+01:00$",
    ):
        import_access_log(
            cat,
            [
                "path,time\n",
                f"{scanned_path},2026-11-10T09:00:00Z\n",
                f"{scanned_path},2026-11-10T10:00:00\n",
            ],
        )

    with pytest.raises(
        AccessLogRefused,
        match=r"^line 2: 'yesterday' is not a time like 2026-11-03T09:15:00Z$",
    ):
        import_access_log(cat, ["path,time\n", f"{scanned_path},yesterday\n"])

    assert cat.connection.execute("SELECT count(*) FROM file_openings").fetchone()[0] == 0

    good = [
        "path,time\n",
        f"{scanned_path},2026-11-10T09:00:00Z\n",
        f"{scanned_path},2026-11-11T09:00:00Z\n",
    ]
    first = import_access_log(cat, good)
    assert (first.recorded, first.repeated) == (2, 0)
    second = import_access_log(cat, good)
    assert (second.recorded, second.repeated) == (0, 2)
