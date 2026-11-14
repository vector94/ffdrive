"""Search: words and exact codes, the meaning of the text, and slide pictures in one query.

The permission filter goes inside every list, never after them, so a person allowed only a few files still gets all
of them. A newer version they may open takes the place of an older hit; one they may not open changes nothing. Last,
Postgres checks every hit again, so a permission taken away a moment ago, before the index caught up, never lets a
piece through.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from datetime import datetime

from ffdrive.core.catalogue import Catalogue
from ffdrive.engines.embeddings.interface import Embedder, EmbedderUnavailable
from ffdrive.engines.search_index.interface import QueryVectors, SearchFilters, SearchIndex, SearchUnavailable
from ffdrive.kg.service import expand_ranked_with_graph
from ffdrive.processing.library import time_param
from ffdrive.search.pieces import codes_of
from ffdrive.storage.scan import doc_number_from_name_or_meta

TOP_PER_LIST = 50  # to tune (Stage 3)


@dataclass(frozen=True)
class SearchHit:
    piece_id: int
    content_id: int
    content_kind: str
    name: str
    places: list[str]
    page_number: int | None
    start_s: float | None
    end_s: float | None
    slide_id: int | None
    slide_text: str
    spoken_text: str
    revision: str | None
    source_date: datetime | None
    date_source: str
    older_version: str | None
    score: float
    link: str
    file_id: int | None = None


@dataclass
class SearchResult:
    hits: list[SearchHit]
    steps: list[dict] = field(default_factory=list)


def search_pieces(catalogue: Catalogue, index: SearchIndex, embedder: Embedder | None, query: str, *,
                  principals: frozenset[str], filters: SearchFilters | None = None, limit: int = 10) -> SearchResult:
    filters = filters or SearchFilters()
    allowed = sorted(set(principals) | {"*"})
    steps: list[dict] = []
    places = _open_places(catalogue, allowed)
    if filters.places is not None:  # a place the person may not open is never searched on, nor confirmed to exist
        kept = [place for place in filters.places if place in places]
        if not kept:
            return SearchResult([], steps)
        filters = replace(filters, places=kept)
    ranked = _query_index(index, embedder, query, allowed, filters, steps)
    ranked = expand_ranked_with_graph(catalogue, query, ranked, allowed, filters, steps)
    started = time.monotonic()
    pieces = _pieces(catalogue, [piece_id for piece_id, _ in ranked])
    open_contents = _open_contents(catalogue, {p["superseded_in"] for p in pieces.values() if p["superseded_in"]},
                                   allowed)
    chosen: list[tuple[int, float, str | None]] = []  # piece, score, older-version label
    taken: set[int] = set()
    for piece_id, score in ranked:
        piece = pieces.get(piece_id)
        if piece is None:
            continue
        if filters.places and piece["superseded_in"] is not None \
                and not _held_in(catalogue, piece["superseded_in"], filters.places):
            # its newer version lies outside the places chosen: the hit stays where it was found, said to be older
            if piece_id not in taken:
                chosen.append((piece_id, score, _older_label(catalogue, piece)))
                taken.add(piece_id)
            continue
        if filters.include_older_versions:
            label = _older_label(catalogue, piece) if piece["superseded_in"] in open_contents else None
            newest = _newest_open(catalogue, piece, pieces, open_contents, allowed)
            for pid, lab in ((piece_id, label), (newest, None)):
                if pid is not None and pid not in taken:
                    chosen.append((pid, score, lab))
                    taken.add(pid)
            continue
        newest = _newest_open(catalogue, piece, pieces, open_contents, allowed)
        if newest is not None and newest not in taken:
            chosen.append((newest, score, None))
            taken.add(newest)
    visible = _open_pieces(catalogue, [pid for pid, _, _ in chosen], allowed)
    dropped = sum(1 for pid, _, _ in chosen if pid not in visible)
    chosen = [entry for entry in chosen if entry[0] in visible][:limit]
    steps.append({"step": "check", "detail": "versions and permissions checked again in the catalogue",
                  "dropped": dropped, "ms": round((time.monotonic() - started) * 1000)})
    pieces |= _pieces(catalogue, [pid for pid, _, _ in chosen if pid not in pieces])
    file_ids = first_visible_files(catalogue, {pieces[pid]["content_id"] for pid, _, _ in chosen}, allowed)
    return SearchResult(
        [_hit(catalogue, pieces[pid], score, label, places, file_ids.get(pieces[pid]["content_id"]))
         for pid, score, label in chosen],
        steps,
    )


def where_of(hit: SearchHit) -> str:
    """Where a passage is, in words: a recording's moment and slide, or a document's page or slide."""
    if hit.content_kind == "recording":
        seconds = int(hit.start_s or 0)
        moment = f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
        return f"{moment}, slide {hit.page_number}" if hit.page_number is not None else moment
    return f"{'slide' if hit.content_kind == 'pptx' else 'page'} {hit.page_number}"


# --- the index -------------------------------------------------------------------------------------------------------

def _query_index(index: SearchIndex, embedder: Embedder | None, query: str, allowed: list[str],
                 filters: SearchFilters, steps: list[dict]) -> list[tuple[int, float]]:
    codes = codes_of(query)
    if number := doc_number_from_name_or_meta("", query):  # "1/155 19-FGC 101 0490" is one code, as on the pieces
        codes.append(number.lower())
    vector, note = None, None
    if embedder is not None:
        try:
            vector = embedder.embed_query(query).tolist()
        except EmbedderUnavailable:
            note = "words only"
    else:
        note = "words only"
    started = time.monotonic()
    ranked = index.query(query, QueryVectors(vector, vector) if vector is not None else None, allowed, filters,
                         TOP_PER_LIST, codes=codes)
    steps.append({"step": "search", "lists": ["words and codes"] + (["text", "pictures"] if vector else []),
                  "codes": codes, "found": len(ranked), "ms": round((time.monotonic() - started) * 1000),
                  **({"note": note} if note else {})})
    return ranked


# --- the catalogue ---------------------------------------------------------------------------------------------------

_PIECE = ("SELECT p.id, p.content_id, c.kind, p.page_number, p.start_s, p.end_s, p.slide_id, p.slide_text, "
          "p.spoken_text, p.source_date, p.date_source, p.superseded_in, p.successor_id "
          "FROM pieces p JOIN contents c ON c.id = p.content_id WHERE p.id = ANY(%s)")
_FIELDS = ("id", "content_id", "kind", "page_number", "start_s", "end_s", "slide_id", "slide_text", "spoken_text",
           "source_date", "date_source", "superseded_in", "successor_id")


def _pieces(catalogue: Catalogue, piece_ids: list[int]) -> dict[int, dict]:
    if not piece_ids:
        return {}
    return {row[0]: dict(zip(_FIELDS, row)) for row in catalogue.connection.execute(_PIECE, (list(piece_ids),))}


def first_visible_files(catalogue: Catalogue, content_ids: set[int], allowed: list[str]) -> dict[int, int]:
    """Each content's lowest-id active file in a scanned place open to `allowed`."""
    if not content_ids:
        return {}
    rows = catalogue.connection.execute(
        "SELECT DISTINCT ON (f.content_id) f.content_id, f.id "
        "FROM files f JOIN places p ON p.id = f.place_id "
        "WHERE p.kind <> 'app' AND f.state IN ('active', 'compressed') AND p.acl_principals && %s::text[] "
        "AND f.content_id = ANY(%s) "
        "ORDER BY f.content_id, f.id",
        (allowed, sorted(content_ids)),
    ).fetchall()
    return {int(cid): int(fid) for cid, fid in rows}


def _open_contents(catalogue: Catalogue, content_ids: set[int], allowed: list[str]) -> set[int]:
    if not content_ids:
        return set()
    return {row[0] for row in catalogue.connection.execute(
        "SELECT content_id FROM content_access WHERE content_id = ANY(%s) AND allowed_principals && %s::text[]",
        (sorted(content_ids), allowed))}


def _open_places(catalogue: Catalogue, allowed: list[str]) -> set[str]:
    """The places the person may open: only these are named on a hit, or searched on."""
    return {row[0] for row in catalogue.connection.execute(
        "SELECT name FROM places WHERE acl_principals && %s::text[]", (allowed,))}


def _open_pieces(catalogue: Catalogue, piece_ids: list[int], allowed: list[str]) -> set[int]:
    if not piece_ids:
        return set()
    return {row[0] for row in catalogue.connection.execute(
        "SELECT piece_id FROM piece_access WHERE piece_id = ANY(%s) AND allowed_principals && %s::text[]",
        (list(piece_ids), allowed))}


def _newest_open(catalogue: Catalogue, piece: dict, pieces: dict[int, dict], open_contents: set[int],
                 allowed: list[str]) -> int | None:
    """The piece to show for a hit: its successor while the next version is open to the person, following chains;
    None when the newest open version dropped the slide. A version they may not open changes nothing."""
    current, seen = piece, {piece["id"]}
    while current["superseded_in"] is not None:
        newer = current["superseded_in"]
        if newer not in open_contents:
            if not _open_contents(catalogue, {newer}, allowed):
                break
            open_contents.add(newer)
        if current["successor_id"] is None:
            return None  # the newest version they may open dropped this slide
        successor = pieces.get(current["successor_id"]) or _pieces(catalogue, [current["successor_id"]]).get(
            current["successor_id"])
        if successor is None or successor["id"] in seen:
            break
        pieces[successor["id"]] = successor
        current = successor
        seen.add(current["id"])
    return current["id"]


def _held_in(catalogue: Catalogue, content_id: int, places: list[str]) -> bool:
    """Whether a copy of the content is in one of the places named."""
    return bool(set(catalogue.place_names_by_content(content_id).get(content_id, [])) & set(places))


def _older_label(catalogue: Catalogue, piece: dict) -> str:
    revision, _, _ = catalogue.document_dates(piece["content_id"]).get(piece["content_id"], (None, None, ""))
    return f"Older version: Rev {revision}" if revision else "Older version"


def _hit(catalogue: Catalogue, piece: dict, score: float, older_version: str | None, open_places: set[str],
         file_id: int | None = None) -> SearchHit:
    content_id = piece["content_id"]
    revision, _, _ = catalogue.document_dates(content_id).get(content_id, (None, None, "unknown"))
    recording = piece["kind"] == "recording"
    link = (f"#/library/{content_id}?t={time_param(piece['start_s'] or 0.0)}" if recording
            else f"#/library/{content_id}?page={piece['page_number']}")
    return SearchHit(
        piece_id=piece["id"], content_id=content_id, content_kind=piece["kind"],
        name=catalogue.source(content_id).path.name,
        places=[p for p in catalogue.place_names_by_content(content_id).get(content_id, []) if p in open_places],
        page_number=piece["page_number"], start_s=piece["start_s"], end_s=piece["end_s"], slide_id=piece["slide_id"],
        slide_text=piece["slide_text"], spoken_text=piece["spoken_text"], revision=revision,
        source_date=piece["source_date"], date_source=piece["date_source"], older_version=older_version,
        score=score, link=link, file_id=file_id)
