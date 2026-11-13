"""The search copy: an OpenSearch index of the pieces, which Postgres can always rebuild.

Each document holds what search filters and ranks on: the piece's text and exact codes, its two vectors when it has
them, who may open it, where its copies are, and its version marks. Everything shown to a person is read from
Postgres again before it leaves the server.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from opensearchpy import OpenSearch

from ffdrive import services
from ffdrive.core.catalogue import Catalogue
from ffdrive.engines.embeddings.interface import DIMENSIONS

INDEX = "ffdrive_pieces"
PIPELINE = "ffdrive_rrf"
RRF_RANK_CONSTANT = 60  # to tune (Stage 3)
HNSW = {"m": 16, "ef_construction": 128}  # to tune
EF_SEARCH = 100  # to tune

_VECTOR = {"type": "knn_vector", "dimension": DIMENSIONS,
           "method": {"name": "hnsw", "engine": "faiss", "space_type": "innerproduct", "parameters": HNSW}}
MAPPING = {
    "settings": {"index.knn": True, "index.knn.algo_param.ef_search": EF_SEARCH},
    "mappings": {"properties": {
        "resolved_text": {"type": "text"},
        "exact_codes": {"type": "keyword"},
        "allowed_principals": {"type": "keyword"},
        "place_names": {"type": "keyword"},
        "content_kind": {"type": "keyword"},
        "date_source": {"type": "keyword"},
        "piece_id": {"type": "long"},
        "content_id": {"type": "long"},
        "superseded_in": {"type": "long"},
        "successor_id": {"type": "long"},
        "source_date": {"type": "date"},
        "text_vec": _VECTOR,
        "image_vec": _VECTOR,
    }},
}


@dataclass(frozen=True)
class IndexTarget:
    client: OpenSearch
    index: str = INDEX
    pipeline: str = PIPELINE

    @classmethod
    def connect(cls, url: str | None = None, *, index: str | None = None, pipeline: str | None = None) -> IndexTarget:
        """The search engine at `url` (else FFDRIVE_OPENSEARCH_URL, else this laptop's), and the index and pipeline
        named (else FFDRIVE_OPENSEARCH_INDEX and FFDRIVE_OPENSEARCH_PIPELINE, else the real ones). Connects lazily."""
        return cls(OpenSearch(url or services.opensearch_url(), timeout=30),
                   index or os.environ.get("FFDRIVE_OPENSEARCH_INDEX", INDEX),
                   pipeline or os.environ.get("FFDRIVE_OPENSEARCH_PIPELINE", PIPELINE))


def ensure_index(target: IndexTarget) -> None:
    if not target.client.indices.exists(index=target.index):
        target.client.indices.create(index=target.index, body=MAPPING)


def ensure_pipeline(target: IndexTarget) -> None:
    """The search pipeline that merges the three lists by reciprocal rank fusion."""
    target.client.transport.perform_request("PUT", f"/_search/pipeline/{target.pipeline}", body={
        "description": "ffdrive: merge words, text vectors and picture vectors by rank",
        "phase_results_processors": [{"score-ranker-processor": {
            "combination": {"technique": "rrf", "rank_constant": RRF_RANK_CONSTANT}}}]})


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
        "WHERE f.content_id = %s AND f.state = 'active' ORDER BY pl.name", (content_id,))]
