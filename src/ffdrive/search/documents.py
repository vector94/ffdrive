"""What the search index holds of a piece: its document, read from Postgres as the piece is now."""

from __future__ import annotations

from ffdrive.core.catalogue import Catalogue


def document_for(catalogue: Catalogue, piece_id: int) -> dict | None:
    """The piece as the index holds it, or None when it is gone or nobody may open it. Missing vectors are left out,
    never sent as null."""
    row = catalogue.connection.execute(
        "SELECT p.content_id, p.resolved_text, p.exact_codes, p.date_source, p.source_date, p.superseded_in, "
        "p.successor_id, c.kind, a.allowed_principals, v.text_vec, v.image_vec "
        "FROM pieces p JOIN piece_access a ON a.piece_id = p.id JOIN contents c ON c.id = p.content_id "
        "LEFT JOIN piece_vectors v ON v.piece_id = p.id WHERE p.id = %s", (piece_id,)).fetchone()
    if row is None or not row[8]:
        return None
    content_id, text, codes, date_source, source_date, superseded_in, successor_id, kind, allowed, text_vec, image_vec = row
    document = {
        "piece_id": piece_id, "content_id": content_id, "resolved_text": text, "exact_codes": list(codes),
        "allowed_principals": list(allowed), "content_kind": kind, "date_source": date_source,
        "place_names": _active_places(catalogue, content_id),
        "superseded_in": superseded_in, "successor_id": successor_id,
    }
    if source_date is not None:
        document["source_date"] = source_date.isoformat()
    if text_vec is not None:
        document["text_vec"] = list(text_vec)
    if image_vec is not None:
        document["image_vec"] = list(image_vec)
    return document


def _active_places(catalogue: Catalogue, content_id: int) -> list[str]:
    return [row[0] for row in catalogue.connection.execute(
        "SELECT DISTINCT pl.name FROM files f JOIN places pl ON pl.id = f.place_id "
        "WHERE f.content_id = %s AND f.state IN ('active', 'compressed') ORDER BY pl.name", (content_id,))]
