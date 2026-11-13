from __future__ import annotations

from collections.abc import Iterable

import psycopg
from psycopg.types.json import Jsonb

from ffdrive.db.catalogue import Catalogue


def remember_places(catalogue: Catalogue, content_ids: Iterable[int]) -> None:
    """For each content with active copies in storage, remember the places that hold them."""
    ids = sorted(set(content_ids))
    if ids:
        catalogue.connection.execute(
            "UPDATE contents c SET last_place_ids = s.ids FROM ("
            " SELECT f.content_id, array_agg(DISTINCT f.place_id ORDER BY f.place_id) AS ids"
            " FROM files f JOIN places pl ON pl.id = f.place_id"
            " WHERE f.state = 'active' AND pl.kind <> 'app' AND f.content_id = ANY(%s) GROUP BY f.content_id) s "
            "WHERE c.id = s.content_id AND c.last_place_ids IS DISTINCT FROM s.ids", (ids,))


def keep_access(catalogue: Catalogue, content_ids: Iterable[int]) -> None:
    """Keep who may open each content now: run just before the places that decide it are forgotten."""
    ids = sorted(set(content_ids))
    if ids:
        catalogue.connection.execute(
            "UPDATE contents c SET last_principals = a.allowed_principals FROM content_access a "
            "WHERE a.content_id = c.id AND c.id = ANY(%s) AND a.allowed_principals IS NOT NULL", (ids,))


def queue_contents(catalogue: Catalogue, content_ids: Iterable[int]) -> int:
    """Remember where these contents are, then queue each of their pieces for the index. Returns the rows queued."""
    ids = sorted(set(content_ids))
    if not ids:
        return 0
    remember_places(catalogue, ids)
    return catalogue.connection.execute(
        "INSERT INTO outbox (op, piece_id) SELECT 'upsert_piece', id FROM pieces WHERE content_id = ANY(%s) "
        "ORDER BY id", (ids,)).rowcount


def queue_pieces(catalogue: Catalogue, piece_ids: Iterable[int]) -> None:
    """Queue these pieces for the index, each as it is when the row is applied."""
    with catalogue.connection.cursor() as cursor:
        cursor.executemany("INSERT INTO outbox (op, piece_id) VALUES ('upsert_piece', %s)", [(i,) for i in piece_ids])


def queue_every_piece(catalogue: Catalogue) -> int:
    """Queue every piece for the index, as a rebuild does. Returns how many there are."""
    return catalogue.connection.execute(
        "INSERT INTO outbox (op, piece_id) SELECT 'upsert_piece', id FROM pieces ORDER BY id").rowcount


def take_drain_lock(catalogue: Catalogue) -> None:
    """Inside a transaction: wait until no other process applies the outbox, then keep the others out until it
    ends."""
    catalogue.connection.execute("SELECT pg_advisory_xact_lock(hashtext('ffdrive-outbox'))")


def waiting_rows(catalogue: Catalogue, batch_size: int) -> list[tuple[int, int]]:
    """The oldest rows not applied yet, as (row id, piece id), locked until the transaction ends."""
    return catalogue.connection.execute(
        "SELECT id, piece_id FROM outbox WHERE processed_at IS NULL ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED",
        (batch_size,)).fetchall()


def mark_applied(catalogue: Catalogue, row_ids: list[int]) -> None:
    catalogue.connection.execute("UPDATE outbox SET processed_at = now() WHERE id = ANY(%s)", (row_ids,))


def note_refused(catalogue: Catalogue, row_ids: list[int], piece_id: int, reason: str) -> None:
    """Keep, with a piece's rows, why the index refused it."""
    catalogue.connection.execute("UPDATE outbox SET payload = payload || %s WHERE id = ANY(%s) AND piece_id = %s",
                                 (Jsonb({"error": reason}), row_ids, piece_id))


def mark_all_applied(catalogue: Catalogue) -> None:
    """Close every waiting row: a rebuild of the index covers them."""
    catalogue.connection.execute("UPDATE outbox SET processed_at = now() WHERE processed_at IS NULL")


def waiting_count(conn: psycopg.Connection) -> int:
    """How many rows wait to be applied to the index."""
    return conn.execute("SELECT count(*) FROM outbox WHERE processed_at IS NULL").fetchone()[0]


def content_ids(catalogue: Catalogue) -> list[int]:
    """The id of every content."""
    return [row[0] for row in catalogue.connection.execute("SELECT id FROM contents")]
