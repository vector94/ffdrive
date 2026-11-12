"""The outbox: what the search index must change, written in the same transaction as the change in the catalogue.

Postgres stays the truth. Each row only says that a piece changed; the worker that applies the rows reads the piece's
state at that moment, so it indexes the piece, or removes it when it is gone or nobody may open it. This module also
keeps what decides who may open a content once its copies are gone (the content_access view): the storage places of
its last active copies, and the permissions kept just before those places are forgotten.
"""
from __future__ import annotations

from collections.abc import Iterable

from ffdrive.catalogue import Catalogue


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


def queue_removals(catalogue: Catalogue, piece_ids: Iterable[int]) -> int:
    """Queue pieces that are about to be deleted, so the index drops them too. Returns the rows queued."""
    ids = sorted(set(piece_ids))
    if not ids:
        return 0
    with catalogue.connection.cursor() as cursor:
        cursor.executemany("INSERT INTO outbox (op, piece_id) VALUES ('delete_piece', %s)", [(i,) for i in ids])
    return len(ids)
