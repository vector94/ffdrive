from __future__ import annotations

from datetime import datetime, timedelta

from ffdrive.db.catalogue import Catalogue

PRESENT = "f.state IN ('active', 'empty', 'unreadable')"


def recent_accesses(catalogue: Catalogue, since: datetime, until: datetime) -> dict[int, int]:
    return dict(catalogue.connection.execute(
        "SELECT file_id, count(*) FROM file_accesses WHERE at > %s AND at <= %s GROUP BY file_id",
        (since, until)).fetchall())


def importance_inputs(catalogue: Catalogue) -> list[tuple[int, datetime | None, float | None]]:
    return catalogue.connection.execute(
        "SELECT f.id, f.modified_at, f.importance FROM files f JOIN places p ON p.id = f.place_id "
        f"WHERE p.kind <> 'app' AND {PRESENT}").fetchall()


def record_access(catalogue: Catalogue, file_id: int, at: datetime, source: str, by_whom: str = "") -> bool:
    return catalogue.connection.execute(
        "INSERT INTO file_accesses (file_id, at, source, by_whom) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (file_id, at, source, by_whom)).rowcount == 1


def record_opening(catalogue: Catalogue, content_id: int, by_whom: str, now: datetime, gap: timedelta) -> int:
    return catalogue.connection.execute(
        "INSERT INTO file_accesses (file_id, at, source, by_whom) "
        "SELECT f.id, %s, 'viewer', %s FROM files f JOIN places p ON p.id = f.place_id "
        "WHERE f.content_id = %s AND p.kind <> 'app' AND f.state = 'active' AND NOT EXISTS ("
        "  SELECT 1 FROM file_accesses a WHERE a.file_id = f.id AND a.source = 'viewer' AND a.by_whom = %s "
        "  AND a.at > %s) ON CONFLICT DO NOTHING",
        (now, by_whom, content_id, by_whom, now - gap)).rowcount


def scanned_paths(catalogue: Catalogue) -> dict[str, int]:
    return dict(catalogue.connection.execute(
        "SELECT f.path, f.id FROM files f JOIN places p ON p.id = f.place_id "
        f"WHERE p.kind <> 'app' AND {PRESENT}").fetchall())
