"""Search vectors for the pieces: the index step after processing gives each piece its vectors, made by the search
model engine. Without a search model, pieces are still searchable by their words, and processing never fails because
of it."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ffdrive.db import outbox as db_outbox, pieces as db_pieces
from ffdrive.db.catalogue import Catalogue
from ffdrive.engines.embeddings.interface import MISSING, Embedder


def meaning_status(embedder: "Embedder | None") -> tuple[bool, str]:
    """Whether search by meaning works in this process, and what to say about it."""
    if embedder is None:
        return False, "Search by meaning is not set up in this app; it searches by words."
    available = getattr(embedder, "available", None)
    if available is None or available():
        return True, "Search by meaning is on."
    return False, f"Search by meaning is off: {MISSING}."


def embed_pending(catalogue: Catalogue, embedder: Embedder, data_dir: Path, *, content_id: int | None = None,
                  batch_size: int = 16, progress: Callable[[float], None] | None = None) -> int:
    """Give every piece without vectors (of one content, or all) its text vector and its slide picture's vector,
    and queue each for the index. Returns how many pieces were embedded. Raises EmbedderUnavailable when the model
    cannot run; the pieces embedded until then keep their vectors."""
    from ffdrive.processing.library import slide_picture  # here: library uses the modules that use this one

    rows = db_pieces.pieces_without_vectors(catalogue, content_id)
    done = 0
    for start in range(0, len(rows), batch_size):
        batch = rows[start:start + batch_size]
        texts = embedder.embed_texts([text for _, _, text in batch])
        pictures = {slide_id: slide_picture(catalogue, slide_id, Path(data_dir))
                    for slide_id in {slide_id for _, slide_id, _ in batch if slide_id is not None}}
        drawn = sorted({path for path in pictures.values() if path is not None})
        by_path = dict(zip(drawn, embedder.embed_images(drawn))) if drawn else {}
        written = []
        with catalogue.transaction():
            for (piece_id, slide_id, _), text_vec in zip(batch, texts):
                picture = pictures.get(slide_id) if slide_id is not None else None
                image_vec = by_path.get(picture) if picture is not None else None
                if db_pieces.add_vectors(  # a piece deleted meanwhile, by processing its file again, is skipped
                        catalogue, piece_id, embedder.model_name, text_vec.tolist(),
                        image_vec.tolist() if image_vec is not None else None):
                    written.append(piece_id)
            db_outbox.queue_pieces(catalogue, written)
        done += len(written)
        if progress is not None:
            progress(min(1.0, (start + len(batch)) / len(rows)))
    return done
