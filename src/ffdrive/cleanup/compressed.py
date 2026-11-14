from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ffdrive.core.catalogue import Catalogue


@dataclass(frozen=True)
class Compressed:
    """A file precise compression replaced by its flag file, and the original as it was."""

    file_id: int
    place_id: int
    path: Path  # where the original was, and is rebuilt to
    flag_path: Path
    sha256: str
    size_bytes: int
    content_method: str | None
    content_sha256: str | None
    flag_bytes: int
    mark_id: int | None
    compressed_at: datetime
    rebuild_problem: str | None


_SELECT = ("SELECT c.file_id, f.place_id, f.path, c.flag_path, c.sha256, c.size_bytes, c.content_method, "
           "c.content_sha256, c.flag_bytes, c.mark_id, c.compressed_at, c.rebuild_problem "
           "FROM compressed_files c JOIN files f ON f.id = c.file_id")


def _compressed(row: tuple) -> Compressed:
    file_id, place_id, path, flag, *rest = row
    return Compressed(file_id, place_id, Path(path), Path(flag), *rest)


def stored_chunks(catalogue: Catalogue, place_id: int) -> dict[str, int]:
    """The units the place's store holds, by SHA-256, with their size."""
    return dict(catalogue.connection.execute("SELECT sha256, size_bytes FROM chunk_store WHERE place_id = %s",
                                             (place_id,)).fetchall())


def add_chunk(catalogue: Catalogue, place_id: int, sha256: str, size: int, stored: int, now: datetime) -> None:
    catalogue.connection.execute(
        "INSERT INTO chunk_store (place_id, sha256, size_bytes, stored_bytes, stored_at) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (place_id, sha256) DO NOTHING", (place_id, sha256, size, stored, now))


def drop_chunks(catalogue: Catalogue, place_id: int, shas: set[str]) -> None:
    catalogue.connection.execute("DELETE FROM chunk_store WHERE place_id = %s AND sha256 = ANY(%s)",
                                 (place_id, sorted(shas)))


def unnamed_chunks(catalogue: Catalogue, named_since: datetime) -> dict[int, set[str]]:
    """By place, the units its store holds that no compressed file of the place takes any more, leaving out those a
    flag file on disk was found to name since `named_since`."""
    found: dict[int, set[str]] = {}
    for place_id, sha in catalogue.connection.execute(
            "SELECT s.place_id, s.sha256 FROM chunk_store s WHERE (s.named_at IS NULL OR s.named_at < %s) "
            "AND NOT EXISTS (SELECT 1 FROM compressed_chunks k JOIN files f ON f.id = k.file_id "
            "  WHERE k.sha256 = s.sha256 AND f.place_id = s.place_id)", (named_since,)):
        found.setdefault(place_id, set()).add(sha)
    return found


def named_on_disk(catalogue: Catalogue, place_id: int, shas: set[str], now: datetime) -> None:
    """These units are named by a flag file on disk, though by no record: kept, and not looked for again a while."""
    catalogue.connection.execute("UPDATE chunk_store SET named_at = %s WHERE place_id = %s AND sha256 = ANY(%s)",
                                 (now, place_id, sorted(shas)))


def add_compressed(catalogue: Catalogue, file_id: int, flag_path: Path, original: dict, flag_bytes: int,
                   mark_id: int | None, now: datetime, chunks: set[str]) -> None:
    catalogue.connection.execute(
        "INSERT INTO compressed_files (file_id, flag_path, sha256, size_bytes, content_method, content_sha256, "
        "flag_bytes, mark_id, compressed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (file_id, str(flag_path), original["sha256"], original["size"], original["content_method"],
         original["content_sha256"], flag_bytes, mark_id, now))
    with catalogue.connection.cursor() as cur:
        cur.executemany("INSERT INTO compressed_chunks (file_id, sha256) VALUES (%s, %s)",
                        [(file_id, sha) for sha in sorted(chunks)])


def compressed(catalogue: Catalogue, file_id: int) -> Compressed | None:
    row = catalogue.connection.execute(_SELECT + " WHERE c.file_id = %s", (file_id,)).fetchone()
    return _compressed(row) if row else None


def compressed_in(catalogue: Catalogue, place_id: int | None = None) -> list[Compressed]:
    """The compressed files of a place, or of every place, by path."""
    return [_compressed(row) for row in catalogue.connection.execute(
        _SELECT + " WHERE %s::bigint IS NULL OR f.place_id = %s ORDER BY f.path", (place_id, place_id))]


def flag_paths_under(catalogue: Catalogue, folder: Path) -> set[Path]:
    """The flag files recorded in this folder and below: ffdrive's own, never files of a place."""
    return {Path(row[0]) for row in catalogue.connection.execute(
        "SELECT flag_path FROM compressed_files WHERE starts_with(flag_path, %s)", (str(folder).rstrip("/") + "/",))}


def chunks_of(catalogue: Catalogue, file_id: int) -> set[str]:
    return {row[0] for row in catalogue.connection.execute(
        "SELECT sha256 FROM compressed_chunks WHERE file_id = %s", (file_id,))}


def remove_compressed(catalogue: Catalogue, file_id: int) -> None:
    catalogue.connection.execute("DELETE FROM compressed_files WHERE file_id = %s", (file_id,))


def set_problem(catalogue: Catalogue, file_id: int, problem: str | None) -> None:
    catalogue.connection.execute("UPDATE compressed_files SET rebuild_problem = %s WHERE file_id = %s",
                                 (problem, file_id))


def own_bytes(catalogue: Catalogue) -> tuple[int, int]:
    """What precise compression takes: the flag files, and the stores' chunks."""
    flags = catalogue.connection.execute("SELECT COALESCE(sum(flag_bytes), 0)::bigint FROM compressed_files "
                                         "JOIN files f ON f.id = file_id WHERE f.state = 'compressed'").fetchone()[0]
    store = catalogue.connection.execute("SELECT COALESCE(sum(stored_bytes), 0)::bigint FROM chunk_store"
                                         ).fetchone()[0]
    return flags, store
