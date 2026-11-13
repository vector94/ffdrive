"""Search: words and exact codes, the meaning of the text, and slide pictures in one query.

The permission filter goes inside every list, never after them, so a person allowed only a few files still gets all
of them. A newer version they may open takes the place of an older hit; one they may not open changes nothing. Last,
Postgres checks every hit again, so a permission taken away a moment ago, before the index caught up, never lets a
piece through.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime

from opensearchpy.exceptions import ConnectionError as SearchUnreachable
from opensearchpy.exceptions import TransportError

from ffdrive.core.catalogue import Catalogue
from ffdrive.engines.embeddings.interface import Embedder, EmbedderUnavailable
from ffdrive.processing.library import time_param
from ffdrive.opensearch_index import IndexTarget
from ffdrive.search.pieces import codes_of
from ffdrive.storage.scan import doc_number_from_name_or_meta
from ffdrive.services import START_OPENSEARCH

TOP_PER_LIST = 50  # to tune (Stage 3)
CODE_BOOST = 4.0  # to tune


class SearchUnavailable(Exception):
    """The search engine does not answer; the message says how to start it."""


@dataclass(frozen=True)
class SearchFilters:
    places: list[str] | None = None
    kinds: list[str] | None = None  # recording, pdf, pptx, document or image
    after: date | None = None
    before: date | None = None
    include_older_versions: bool = False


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


@dataclass
class SearchResult:
    hits: list[SearchHit]
    steps: list[dict] = field(default_factory=list)


def search_pieces(catalogue: Catalogue, target: IndexTarget, embedder: Embedder | None, query: str, *,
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
    ranked = _query_index(target, embedder, query, allowed, filters, steps)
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
    return SearchResult([_hit(catalogue, pieces[pid], score, label, places) for pid, score, label in chosen], steps)


def where_of(hit: SearchHit) -> str:
    """Where a passage is, in words: a recording's moment and slide, or a document's page or slide."""
    if hit.content_kind == "recording":
        seconds = int(hit.start_s or 0)
        moment = f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
        return f"{moment}, slide {hit.page_number}" if hit.page_number is not None else moment
    return f"{'slide' if hit.content_kind == 'pptx' else 'page'} {hit.page_number}"


# --- the index -------------------------------------------------------------------------------------------------------

def _query_index(target: IndexTarget, embedder: Embedder | None, query: str, allowed: list[str],
                 filters: SearchFilters, steps: list[dict]) -> list[tuple[int, float]]:
    permitted = {"bool": {"filter": _filters(allowed, filters)}}
    codes = codes_of(query)
    if number := doc_number_from_name_or_meta("", query):  # "1/155 19-FGC 101 0490" is one code, as on the pieces
        codes.append(number.lower())
    words = {"bool": {"should": [{"match": {"resolved_text": query}}]
                      + ([{"terms": {"exact_codes": codes, "boost": CODE_BOOST}}] if codes else []),
                      "minimum_should_match": 1}}
    vector, note = None, None
    if embedder is not None:
        try:
            vector = embedder.embed_query(query).tolist()
        except EmbedderUnavailable:
            note = "words only"
    else:
        note = "words only"
    started = time.monotonic()
    try:
        if vector is not None:
            knn = [{"knn": {field: {"vector": vector, "k": TOP_PER_LIST, "filter": permitted}}}
                   for field in ("text_vec", "image_vec")]
            reply = target.client.search(index=target.index, params={"search_pipeline": target.pipeline}, body={
                "size": TOP_PER_LIST, "_source": ["piece_id"],
                "query": {"hybrid": {"filter": permitted, "queries": [words, *knn]}}})
        else:  # one list: a plain query, without the pipeline that merges lists
            reply = target.client.search(index=target.index, body={
                "size": TOP_PER_LIST, "_source": ["piece_id"],
                "query": {"bool": {"filter": [permitted], "must": [words]}}})
    except SearchUnreachable:
        raise SearchUnavailable(f"Search is not running: {START_OPENSEARCH}.") from None
    except TransportError as error:  # starting up, or its index or pipeline missing
        raise SearchUnavailable(f"Search could not answer ({error.error}); wait a moment, or {START_OPENSEARCH} and "
                                "run uv run ffdrive reindex.") from None
    hits = reply["hits"]["hits"]
    steps.append({"step": "search", "lists": ["words and codes"] + (["text", "pictures"] if vector else []),
                  "codes": codes, "found": len(hits), "ms": round((time.monotonic() - started) * 1000),
                  **({"note": note} if note else {})})
    return [(int(hit["_source"]["piece_id"]), float(hit["_score"] or 0.0)) for hit in hits]


def _filters(allowed: list[str], filters: SearchFilters) -> list[dict]:
    clauses: list[dict] = [{"terms": {"allowed_principals": allowed}}]
    if filters.places:
        clauses.append({"terms": {"place_names": list(filters.places)}})
    if filters.kinds:
        clauses.append({"terms": {"content_kind": list(filters.kinds)}})
    if filters.after or filters.before:
        span = {"gte": filters.after.isoformat()} if filters.after else {}
        if filters.before:
            span["lte"] = filters.before.isoformat()
        clauses.append({"range": {"source_date": span}})
    return clauses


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


def _older_label(catalogue: Catalogue, piece: dict) -> str:
    revision, _, _ = catalogue.document_dates(piece["content_id"]).get(piece["content_id"], (None, None, ""))
    return f"Older version: Rev {revision}" if revision else "Older version"


def _hit(catalogue: Catalogue, piece: dict, score: float, older_version: str | None, open_places: set[str]) -> SearchHit:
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
        score=score, link=link)
