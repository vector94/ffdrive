"""Today's search index: OpenSearch, in Docker on this computer. A copy of the pieces, which Postgres can always
rebuild: each document holds what search filters and ranks on (the piece's text and exact codes, its two vectors when
it has them, who may open it, where its copies are, its version marks). Words, text vectors and picture vectors are
three lists, merged by reciprocal rank fusion, with the permission filter inside every list.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import httpx
from opensearchpy import OpenSearch, helpers
from opensearchpy.exceptions import ConnectionError as SearchUnreachable
from opensearchpy.exceptions import NotFoundError
from opensearchpy.exceptions import TransportError

from ffdrive.engines.embeddings.interface import DIMENSIONS
from ffdrive.engines.search_index.interface import QueryVectors, SearchFilters, SearchIndex, SearchUnavailable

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
CODE_BOOST = 4.0  # to tune
PIPELINE_BODY = {"description": "ffdrive: merge words, text vectors and picture vectors by rank",
                 "phase_results_processors": [{"score-ranker-processor": {
                     "combination": {"technique": "rrf", "rank_constant": RRF_RANK_CONSTANT}}}]}
TIMEOUT_S = 2.0  # for asking whether it runs
START_OPENSEARCH = "start it with docker compose up -d --wait opensearch"


def create(options: dict) -> SearchIndex:
    """Options: `url` (else FFDRIVE_OPENSEARCH_URL, else this laptop's), and `index` and `pipeline` (else
    FFDRIVE_OPENSEARCH_INDEX and FFDRIVE_OPENSEARCH_PIPELINE, else the real ones)."""
    return OpenSearchIndex.connect(options.get("url"), index=options.get("index"), pipeline=options.get("pipeline"))


@dataclass(frozen=True)
class OpenSearchIndex:
    client: OpenSearch
    index: str = INDEX
    pipeline: str = PIPELINE
    url: str | None = None  # where it runs, for status(); None: FFDRIVE_OPENSEARCH_URL when asked

    @classmethod
    def connect(cls, url: str | None = None, *, index: str | None = None,
                pipeline: str | None = None) -> OpenSearchIndex:
        """The search engine at `url` (else FFDRIVE_OPENSEARCH_URL, else this laptop's), and the index and pipeline
        named (else FFDRIVE_OPENSEARCH_INDEX and FFDRIVE_OPENSEARCH_PIPELINE, else the real ones). Connects lazily."""
        url = url or opensearch_url()
        return cls(OpenSearch(url, timeout=30), index or os.environ.get("FFDRIVE_OPENSEARCH_INDEX", INDEX),
                   pipeline or os.environ.get("FFDRIVE_OPENSEARCH_PIPELINE", PIPELINE), url)

    def status(self) -> tuple[bool, str]:
        return opensearch_status(self.url)

    def ensure(self) -> None:
        """The index with its mapping, made when missing (deleted meanwhile by `ffdrive reindex`, say), and the search
        pipeline that merges the three lists, made when missing. When both are there it only reads: writing the
        pipeline changes the cluster's state each time, and the outbox calls this for every batch."""
        with _answering():
            if not self.client.indices.exists(index=self.index):
                self.client.indices.create(index=self.index, body=MAPPING)
            if not self._has_pipeline():
                self.client.transport.perform_request("PUT", f"/_search/pipeline/{self.pipeline}", body=PIPELINE_BODY)

    def _has_pipeline(self) -> bool:
        try:
            self.client.transport.perform_request("GET", f"/_search/pipeline/{self.pipeline}")
        except NotFoundError:
            return False
        return True

    def write(self, documents: dict[int, dict | None]) -> dict[int, str]:
        actions = [{"_op_type": "index", "_index": self.index, "_id": f"piece_{piece_id}", "_source": document}
                   if document is not None else {"_op_type": "delete", "_index": self.index, "_id": f"piece_{piece_id}"}
                   for piece_id, document in documents.items()]
        with _answering():
            _, errors = helpers.bulk(self.client, actions, raise_on_error=False, raise_on_exception=True)
        refused: dict[int, str] = {}  # a document the index will never take must not hold up the others
        for error in errors:
            op, item = next(iter(error.items()))
            if not (op == "delete" and item.get("status") == 404):
                reason = item.get("error", {})
                refused[int(str(item["_id"]).removeprefix("piece_"))] = (
                    f"{reason.get('type', 'error')}: {reason.get('reason', '')}" if isinstance(reason, dict)
                    else str(reason))[:500]
        return refused

    def refresh(self) -> None:
        with _answering():
            self.client.indices.refresh(index=self.index)

    def query(self, text: str, vectors: QueryVectors | None, allowed: list[str], filters: SearchFilters, limit: int,
              *, codes: list[str] = ()) -> list[tuple[int, float]]:
        permitted = {"bool": {"filter": _filters(allowed, filters)}}
        words = {"bool": {"should": [{"match": {"resolved_text": text}}]
                          + ([{"terms": {"exact_codes": list(codes), "boost": CODE_BOOST}}] if codes else []),
                          "minimum_should_match": 1}}
        lists = [(field, vector) for field, vector in (("text_vec", vectors.text), ("image_vec", vectors.image))
                 if vector is not None] if vectors is not None else []
        try:
            if lists:
                knn = [{"knn": {field: {"vector": vector, "k": limit, "filter": permitted}}} for field, vector in lists]
                reply = self.client.search(index=self.index, params={"search_pipeline": self.pipeline}, body={
                    "size": limit, "_source": ["piece_id"],
                    "query": {"hybrid": {"filter": permitted, "queries": [words, *knn]}}})
            else:  # one list: a plain query, without the pipeline that merges lists
                reply = self.client.search(index=self.index, body={
                    "size": limit, "_source": ["piece_id"],
                    "query": {"bool": {"filter": [permitted], "must": [words]}}})
        except SearchUnreachable:
            raise SearchUnavailable(f"Search is not running: {START_OPENSEARCH}.") from None
        except TransportError as error:  # starting up, or its index or pipeline missing
            raise SearchUnavailable(f"Search could not answer ({error.error}); wait a moment, or "
                                    f"{START_OPENSEARCH} and run uv run ffdrive reindex.") from None
        return [(int(hit["_source"]["piece_id"]), float(hit["_score"] or 0.0)) for hit in reply["hits"]["hits"]]

    def drop(self) -> None:
        """The index and its pipeline deleted: ensure() makes both again, the pipeline as it is defined now."""
        with _answering():
            self.client.indices.delete(index=self.index, ignore=[404])
            if self._has_pipeline():
                self.client.transport.perform_request("DELETE", f"/_search/pipeline/{self.pipeline}")


@contextmanager
def _answering() -> Iterator[None]:
    """OpenSearch's errors as SearchUnavailable: how to start it, or what it said."""
    try:
        yield
    except SearchUnreachable:
        raise SearchUnavailable(f"Search is not running: {START_OPENSEARCH}.") from None
    except TransportError as error:
        raise SearchUnavailable(f"Search could not update its index ({error.error}); wait a moment and try again."
                                ) from None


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


def opensearch_url() -> str:
    return os.environ.get("FFDRIVE_OPENSEARCH_URL", "http://127.0.0.1:9200").rstrip("/")


def opensearch_status(url: str | None = None) -> tuple[bool, str]:
    """Whether the search engine answers, and what to say about it."""
    try:
        reply = httpx.get(f"{(url or opensearch_url()).rstrip('/')}/_cluster/health", timeout=TIMEOUT_S)
        status = reply.json().get("status") if reply.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return False, f"Search is not running: {START_OPENSEARCH}."
    if status not in ("green", "yellow"):
        return False, f"Search is starting or not well (its status is {status or 'unknown'}); wait a moment, or " \
                      f"{START_OPENSEARCH}."
    return True, "Search is running."
