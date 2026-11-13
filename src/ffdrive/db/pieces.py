from __future__ import annotations

from datetime import datetime

from ffdrive.db.catalogue import Catalogue

# The columns of a piece as search reads it, with its content's kind.
PIECE_FIELDS = ("id", "content_id", "kind", "page_number", "start_s", "end_s", "slide_id", "slide_text", "spoken_text",
                "source_date", "date_source", "superseded_in", "successor_id")
_PIECE = ("SELECT p.id, p.content_id, c.kind, p.page_number, p.start_s, p.end_s, p.slide_id, p.slide_text, "
          "p.spoken_text, p.source_date, p.date_source, p.superseded_in, p.successor_id "
          "FROM pieces p JOIN contents c ON c.id = p.content_id WHERE p.id = ANY(%s)")


# --- building a content's pieces --------------------------------------------------------------------------------------

def piece_ids_of(catalogue: Catalogue, content_id: int) -> list[int]:
    return [row[0] for row in catalogue.connection.execute("SELECT id FROM pieces WHERE content_id = %s",
                                                           (content_id,))]


def delete_pieces(catalogue: Catalogue, content_id: int) -> None:
    catalogue.connection.execute("DELETE FROM pieces WHERE content_id = %s", (content_id,))


def content_kind_of(catalogue: Catalogue, content_id: int) -> str:
    return catalogue.connection.execute("SELECT kind FROM contents WHERE id = %s", (content_id,)).fetchone()[0]


def doc_number_of(catalogue: Catalogue, content_id: int) -> str | None:
    """The document number of the first file of this content that has one."""
    row = catalogue.connection.execute(
        "SELECT doc_number FROM files WHERE content_id = %s AND doc_number IS NOT NULL ORDER BY id LIMIT 1",
        (content_id,)).fetchone()
    return row[0] if row else None


def add_piece(catalogue: Catalogue, content_id: int, ordinal: int, slide_id: int | None, page_number: int | None,
              start_s: float | None, end_s: float | None, speaker: str | None, slide_text: str, spoken_text: str,
              resolved_text: str, exact_codes: list[str], source_date: datetime | None, date_source: str) -> int:
    """Write one piece and return its id."""
    return catalogue.connection.execute(
        "INSERT INTO pieces (content_id, ordinal, slide_id, page_number, start_s, end_s, speaker, slide_text, "
        "spoken_text, resolved_text, exact_codes, source_date, date_source) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (content_id, ordinal, slide_id, page_number, start_s, end_s, speaker, slide_text, spoken_text, resolved_text,
         exact_codes, source_date, date_source)).fetchone()[0]


# --- which pieces a newer version supersedes --------------------------------------------------------------------------

def contents_with_pieces(catalogue: Catalogue, kinds: tuple[str, ...]) -> set[int]:
    """The contents of these kinds that have pieces."""
    return {row[0] for row in catalogue.connection.execute(
        "SELECT DISTINCT p.content_id FROM pieces p JOIN contents c ON c.id = p.content_id WHERE c.kind = ANY(%s)",
        (list(kinds),))}


def set_superseded(catalogue: Catalogue, piece_id: int, superseded_in: int | None, successor_id: int | None) -> None:
    """Mark a piece as superseded in a newer version, with its copy there; or as not superseded (None, None)."""
    catalogue.connection.execute("UPDATE pieces SET superseded_in = %s, successor_id = %s WHERE id = %s",
                                 (superseded_in, successor_id, piece_id))


# --- search vectors ---------------------------------------------------------------------------------------------------

def pieces_without_vectors(catalogue: Catalogue, content_id: int | None) -> list[tuple[int, int | None, str]]:
    """Every piece without vectors, of one content or of all: (id, slide id, resolved text), by id."""
    return catalogue.connection.execute(
        "SELECT p.id, p.slide_id, p.resolved_text FROM pieces p LEFT JOIN piece_vectors v ON v.piece_id = p.id "
        "WHERE v.piece_id IS NULL AND (%s::bigint IS NULL OR p.content_id = %s) ORDER BY p.id",
        (content_id, content_id)).fetchall()


def add_vectors(catalogue: Catalogue, piece_id: int, model: str, text_vec: list[float],
                image_vec: list[float] | None) -> bool:
    """Give a piece its vectors. False, and nothing written, for a piece deleted meanwhile, by processing its file
    again, or one that has vectors already."""
    return catalogue.connection.execute(
        "INSERT INTO piece_vectors (piece_id, model, text_vec, image_vec) SELECT %s, %s, %s, %s "
        "WHERE EXISTS (SELECT 1 FROM pieces WHERE id = %s) ON CONFLICT (piece_id) DO NOTHING",
        (piece_id, model, text_vec, image_vec, piece_id)).rowcount == 1


# --- what the search index holds of a piece ---------------------------------------------------------------------------

def indexed_piece(catalogue: Catalogue, piece_id: int) -> tuple | None:
    """A piece as it is now, for the index: (content id, resolved text, exact codes, date source, source date,
    superseded in, successor id, content kind, allowed principals, text vector, picture vector); None when gone."""
    return catalogue.connection.execute(
        "SELECT p.content_id, p.resolved_text, p.exact_codes, p.date_source, p.source_date, p.superseded_in, "
        "p.successor_id, c.kind, a.allowed_principals, v.text_vec, v.image_vec "
        "FROM pieces p JOIN piece_access a ON a.piece_id = p.id JOIN contents c ON c.id = p.content_id "
        "LEFT JOIN piece_vectors v ON v.piece_id = p.id WHERE p.id = %s", (piece_id,)).fetchone()


def active_place_names(catalogue: Catalogue, content_id: int) -> list[str]:
    """The names of the places that hold an active copy of this content, by name."""
    return [row[0] for row in catalogue.connection.execute(
        "SELECT DISTINCT pl.name FROM files f JOIN places pl ON pl.id = f.place_id "
        "WHERE f.content_id = %s AND f.state = 'active' ORDER BY pl.name", (content_id,))]


# --- searching --------------------------------------------------------------------------------------------------------

def pieces_by_id(catalogue: Catalogue, piece_ids: list[int]) -> dict[int, dict]:
    """These pieces as search reads them, by id: each a dict of PIECE_FIELDS."""
    if not piece_ids:
        return {}
    return {row[0]: dict(zip(PIECE_FIELDS, row)) for row in catalogue.connection.execute(_PIECE, (list(piece_ids),))}


def open_contents(catalogue: Catalogue, content_ids: set[int], allowed: list[str]) -> set[int]:
    """Those of these contents that someone with these principals may open."""
    if not content_ids:
        return set()
    return {row[0] for row in catalogue.connection.execute(
        "SELECT content_id FROM content_access WHERE content_id = ANY(%s) AND allowed_principals && %s::text[]",
        (sorted(content_ids), allowed))}


def open_places(catalogue: Catalogue, allowed: list[str]) -> set[str]:
    """The names of the places someone with these principals may open."""
    return {row[0] for row in catalogue.connection.execute(
        "SELECT name FROM places WHERE acl_principals && %s::text[]", (allowed,))}


def open_pieces(catalogue: Catalogue, piece_ids: list[int], allowed: list[str]) -> set[int]:
    """Those of these pieces that someone with these principals may open."""
    if not piece_ids:
        return set()
    return {row[0] for row in catalogue.connection.execute(
        "SELECT piece_id FROM piece_access WHERE piece_id = ANY(%s) AND allowed_principals && %s::text[]",
        (list(piece_ids), allowed))}
