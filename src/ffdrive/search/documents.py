"""What the search index holds of a piece: its document, read from Postgres as the piece is now."""

from __future__ import annotations

from ffdrive.db import pieces as db_pieces
from ffdrive.db.catalogue import Catalogue


def document_for(catalogue: Catalogue, piece_id: int) -> dict | None:
    """The piece as the index holds it, or None when it is gone or nobody may open it. Missing vectors are left out,
    never sent as null."""
    row = db_pieces.indexed_piece(catalogue, piece_id)
    if row is None or not row[8]:
        return None
    content_id, text, codes, date_source, source_date, superseded_in, successor_id, kind, allowed, text_vec, image_vec = row
    document = {
        "piece_id": piece_id, "content_id": content_id, "resolved_text": text, "exact_codes": list(codes),
        "allowed_principals": list(allowed), "content_kind": kind, "date_source": date_source,
        "place_names": db_pieces.active_place_names(catalogue, content_id),
        "superseded_in": superseded_in, "successor_id": successor_id,
    }
    if source_date is not None:
        document["source_date"] = source_date.isoformat()
    if text_vec is not None:
        document["text_vec"] = list(text_vec)
    if image_vec is not None:
        document["image_vec"] = list(image_vec)
    return document
