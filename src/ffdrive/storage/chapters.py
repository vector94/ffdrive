from __future__ import annotations

from dataclasses import dataclass

from ffdrive.core.catalogue import Catalogue


@dataclass(frozen=True)
class UnitRow:
    content_id: int
    ordinal: int
    chapter: int
    kind: str
    part: str | None
    start: int | None
    end: int | None
    size: int
    packed: int
    sha256: str


@dataclass(frozen=True)
class ChapterRow:
    content_id: int
    ordinal: int
    kind: str
    title: str
    size: int
    sha256: str


def unsplit(catalogue: Catalogue, content_ids: set[int], method: str) -> set[int]:
    """Those of these contents not split yet by `method`."""
    if not content_ids:
        return set()
    return {row[0] for row in catalogue.connection.execute(
        "SELECT id FROM contents WHERE id = ANY(%s) AND chapters_method IS DISTINCT FROM %s",
        (sorted(content_ids), method))}


def save_split(catalogue: Catalogue, content_id: int, method: str, chapters: list[tuple], units: list[tuple],
               note: str | None) -> None:
    """Keep what a content holds, as split by `method`: chapters as (ordinal, kind, title, size, sha256) and units
    as (ordinal, chapter, kind, part, start, end, size, packed, sha256). `note`: why it could not be split."""
    with catalogue.connection.transaction():
        catalogue.connection.execute("DELETE FROM content_units WHERE content_id = %s", (content_id,))
        catalogue.connection.execute("DELETE FROM content_chapters WHERE content_id = %s", (content_id,))
        with catalogue.connection.cursor() as cur:
            cur.executemany("INSERT INTO content_chapters (content_id, ordinal, kind, title, size_bytes, sha256) "
                            "VALUES (%s, %s, %s, %s, %s, %s)", [(content_id, *row) for row in chapters])
            cur.executemany("INSERT INTO content_units (content_id, ordinal, chapter, kind, part, start_byte, "
                            "end_byte, size_bytes, packed_bytes, sha256) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, "
                            "%s, %s)", [(content_id, *row) for row in units])
        catalogue.connection.execute("UPDATE contents SET chapters_method = %s, chapters_note = %s WHERE id = %s",
                                     (method, note, content_id))


def units_of(catalogue: Catalogue, content_ids: set[int]) -> dict[int, list[UnitRow]]:
    found: dict[int, list[UnitRow]] = {}
    for row in catalogue.connection.execute(
            "SELECT content_id, ordinal, chapter, kind, part, start_byte, end_byte, size_bytes, packed_bytes, sha256 "
            "FROM content_units WHERE content_id = ANY(%s) ORDER BY content_id, ordinal", (sorted(content_ids),)):
        found.setdefault(row[0], []).append(UnitRow(*row))
    return found


def chapters_of(catalogue: Catalogue, content_ids: set[int]) -> dict[int, list[ChapterRow]]:
    found: dict[int, list[ChapterRow]] = {}
    for row in catalogue.connection.execute(
            "SELECT content_id, ordinal, kind, title, size_bytes, sha256 FROM content_chapters "
            "WHERE content_id = ANY(%s) ORDER BY content_id, ordinal", (sorted(content_ids),)):
        found.setdefault(row[0], []).append(ChapterRow(*row))
    return found


def notes_of(catalogue: Catalogue, content_ids: set[int]) -> dict[int, str]:
    """Why each of these contents could not be split, for those that could not."""
    return dict(catalogue.connection.execute(
        "SELECT id, chapters_note FROM contents WHERE id = ANY(%s) AND chapters_note IS NOT NULL",
        (sorted(content_ids),)).fetchall())
