"""The outbox: what the search index must change, written in the same transaction as the change in the catalogue.

Postgres stays the truth. Each row only says that a piece changed; the worker that applies the rows reads the piece's
state at that moment, so it indexes the piece, or removes it when it is gone or nobody may open it. This module also
keeps what decides who may open a content once its copies are gone (the content_access view): the storage places of
its last active copies, and the permissions kept just before those places are forgotten.
"""
from __future__ import annotations

import threading
from collections.abc import Iterable

from psycopg.types.json import Jsonb

from ffdrive.core.catalogue import Catalogue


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


def drain_outbox(catalogue: Catalogue, target, *, batch_size: int = 100) -> int:
    """Apply the waiting rows to the index until none is left, a batch at a time: each piece once per batch,
    indexed as it is now, or removed when it is gone or nobody may open it. A batch is marked done only after the
    index took it. Returns how many rows were applied."""
    from opensearchpy import helpers

    from ffdrive import opensearch_index

    conn, applied = catalogue.connection, 0
    while True:
        opensearch_index.ensure_index(target)  # deleted meanwhile (`ffdrive reindex`): made again with its mapping
        with catalogue.transaction():
            # One drainer at a time, in any process: two that read a piece's state at different moments could
            # otherwise write in the wrong order and leave the index stale for good.
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('ffdrive-outbox'))")
            rows = conn.execute("SELECT id, piece_id FROM outbox WHERE processed_at IS NULL ORDER BY id LIMIT %s "
                                "FOR UPDATE SKIP LOCKED", (batch_size,)).fetchall()
            if not rows:
                break
            actions = []
            for piece_id in sorted({piece_id for _, piece_id in rows}):
                document = opensearch_index.document_for(catalogue, piece_id)
                actions.append({"_op_type": "index", "_index": target.index, "_id": f"piece_{piece_id}",
                                "_source": document} if document is not None
                               else {"_op_type": "delete", "_index": target.index, "_id": f"piece_{piece_id}"})
            _, errors = helpers.bulk(target.client, actions, raise_on_error=False, raise_on_exception=True)
            refused: dict[int, str] = {}  # a document the index will never take must not hold up the others
            for error in errors:
                op, item = next(iter(error.items()))
                if not (op == "delete" and item.get("status") == 404):
                    reason = item.get("error", {})
                    refused[int(str(item["_id"]).removeprefix("piece_"))] = (
                        f"{reason.get('type', 'error')}: {reason.get('reason', '')}" if isinstance(reason, dict)
                        else str(reason))[:500]
            conn.execute("UPDATE outbox SET processed_at = now() WHERE id = ANY(%s)", ([row_id for row_id, _ in rows],))
            for piece_id, reason in refused.items():  # kept with the row, for `ffdrive reindex` and for whoever looks
                conn.execute("UPDATE outbox SET payload = payload || %s WHERE id = ANY(%s) AND piece_id = %s",
                             (Jsonb({"error": reason}), [row_id for row_id, _ in rows], piece_id))
            applied += len(rows)
    if applied:
        target.client.indices.refresh(index=target.index)
    return applied


def drain_now(catalogue: Catalogue) -> int | None:
    """Bring the search index up to date now, as the commands do; None, quietly, when the search engine is not
    running: the rows wait for the next time."""
    from opensearchpy.exceptions import TransportError  # not running, starting, refusing: all the same here

    from ffdrive.opensearch_index import IndexTarget, ensure_index, ensure_pipeline

    target = IndexTarget.connect()
    try:
        ensure_index(target)
        ensure_pipeline(target)
        return drain_outbox(catalogue, target)
    except TransportError:
        return None


def reindex_all(catalogue: Catalogue, target) -> int:
    """Build the index again from Postgres alone, vectors included, without running the embedding model. Returns
    how many pieces it holds."""
    from ffdrive.opensearch_index import ensure_index, ensure_pipeline

    conn = catalogue.connection
    remember_places(catalogue, [row[0] for row in conn.execute("SELECT id FROM contents")])
    target.client.indices.delete(index=target.index, ignore=[404])
    ensure_index(target)
    ensure_pipeline(target)
    with catalogue.transaction():
        conn.execute("UPDATE outbox SET processed_at = now() WHERE processed_at IS NULL")  # the rebuild covers them
        pieces = conn.execute("INSERT INTO outbox (op, piece_id) SELECT 'upsert_piece', id FROM pieces ORDER BY id"
                              ).rowcount
    drain_outbox(catalogue, target)
    return pieces


def queue_removals(catalogue: Catalogue, piece_ids: Iterable[int]) -> int:
    """Queue pieces that are about to be deleted, so the index drops them too. Returns the rows queued."""
    ids = sorted(set(piece_ids))
    if not ids:
        return 0
    with catalogue.connection.cursor() as cursor:
        cursor.executemany("INSERT INTO outbox (op, piece_id) VALUES ('delete_piece', %s)", [(i,) for i in ids])
    return len(ids)


class IndexWorker:
    """Applies the outbox to the index every second while the app runs. When the search engine or the database does
    not answer, it tries again ten seconds later; the rows wait meanwhile."""

    def __init__(self, database_url: str, target):
        self.database_url, self.target = database_url, target
        self.last_error: str | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="ffdrive-index", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _loop(self) -> None:
        from ffdrive.opensearch_index import ensure_index, ensure_pipeline

        catalogue, ready = None, False
        while not self._stop.is_set():
            wait = 1.0
            try:
                if catalogue is None:
                    catalogue = Catalogue.connect(self.database_url)
                if not ready:
                    ensure_index(self.target)
                    ensure_pipeline(self.target)
                    ready = True
                drain_outbox(catalogue, self.target)
                self.last_error = None
            except Exception as error:  # either service may be down for a while; never stop the app for it
                self.last_error, wait, ready = f"{type(error).__name__}: {error}", 10.0, False
                if catalogue is not None:
                    catalogue.close()
                    catalogue = None
            self._stop.wait(wait)
        if catalogue is not None:
            catalogue.close()
