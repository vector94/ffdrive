"""The outbox: what the search index must change, written in the same transaction as the change in the catalogue.

Postgres stays the truth. Each row only says that a piece changed; the worker that applies the rows reads the piece's
state at that moment, so it indexes the piece, or removes it when it is gone or nobody may open it. This module also
keeps what decides who may open a content once its copies are gone (the content_access view): the storage places of
its last active copies, and the permissions kept just before those places are forgotten.
"""
from __future__ import annotations

import threading

from ffdrive.db import outbox as db_outbox
from ffdrive.db.catalogue import Catalogue
from ffdrive.engines.search_index.interface import SearchIndex, SearchUnavailable
from ffdrive.search import documents

keep_access = db_outbox.keep_access
queue_contents = db_outbox.queue_contents
remember_places = db_outbox.remember_places


def drain_outbox(catalogue: Catalogue, index: SearchIndex, *, batch_size: int = 100) -> int:
    """Apply the waiting rows to the index until none is left, a batch at a time: each piece once per batch,
    indexed as it is now, or removed when it is gone or nobody may open it. A batch is marked done only after the
    index took it. Returns how many rows were applied."""
    applied = 0
    while True:
        index.ensure()  # deleted meanwhile (`ffdrive reindex`): made again with its mapping
        with catalogue.transaction():
            # One drainer at a time, in any process: two that read a piece's state at different moments could
            # otherwise write in the wrong order and leave the index stale for good.
            db_outbox.take_drain_lock(catalogue)
            rows = db_outbox.waiting_rows(catalogue, batch_size)
            if not rows:
                break
            refused = index.write({piece_id: documents.document_for(catalogue, piece_id)  # None: removed
                                   for piece_id in sorted({piece_id for _, piece_id in rows})})
            row_ids = [row_id for row_id, _ in rows]
            db_outbox.mark_applied(catalogue, row_ids)
            for piece_id, reason in refused.items():  # kept with the row, for `ffdrive reindex` and for whoever looks
                db_outbox.note_refused(catalogue, row_ids, piece_id, reason)
            applied += len(rows)
    if applied:
        index.refresh()
    return applied


def drain_now(catalogue: Catalogue, index: SearchIndex) -> int | None:
    """Bring the search index up to date now, as the commands do; None, quietly, when it does not answer: the rows
    wait for the next time."""
    try:
        index.ensure()
        return drain_outbox(catalogue, index)
    except SearchUnavailable:  # not running, starting, refusing: all the same here
        return None


def reindex_all(catalogue: Catalogue, index: SearchIndex) -> int:
    """Build the index again from Postgres alone, vectors included, without running the embedding model. Returns
    how many pieces it holds. Raises SearchUnavailable."""
    remember_places(catalogue, db_outbox.content_ids(catalogue))
    index.drop()
    index.ensure()
    with catalogue.transaction():
        db_outbox.mark_all_applied(catalogue)  # the rebuild covers them
        pieces = db_outbox.queue_every_piece(catalogue)
    drain_outbox(catalogue, index)
    return pieces


class IndexWorker:
    """Applies the outbox to the index every second while the app runs. When the search engine or the database does
    not answer, it tries again ten seconds later; the rows wait meanwhile."""

    def __init__(self, database_url: str, index: SearchIndex):
        self.database_url, self.index = database_url, index
        self.last_error: str | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="ffdrive-index", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _loop(self) -> None:
        catalogue, ready = None, False
        while not self._stop.is_set():
            wait = 1.0
            try:
                if catalogue is None:
                    catalogue = Catalogue.connect(self.database_url)
                if not ready:
                    self.index.ensure()
                    ready = True
                drain_outbox(catalogue, self.index)
                self.last_error = None
            except Exception as error:  # either service may be down for a while; never stop the app for it
                self.last_error, wait, ready = f"{type(error).__name__}: {error}", 10.0, False
                if catalogue is not None:
                    catalogue.close()
                    catalogue = None
            self._stop.wait(wait)
        if catalogue is not None:
            catalogue.close()
