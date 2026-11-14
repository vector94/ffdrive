"""Two-stage knowledge-graph ingestion, background worker, file-relation projection, and search expansion."""

from __future__ import annotations

import math
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import combinations
from typing import TYPE_CHECKING

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.number_lock import (
    AliasCollisionError,
    NumberLockConflictError,
    ThingKind,
    ThingRow,
    find_alias_matches_in_text,
    infer_kind_for_exact_code,
    normalize_alias,
)
from ffdrive.engines.extractor.interface import ExtractionResult, Extractor
from ffdrive.engines.search_index.interface import SearchFilters
from ffdrive.kg import store as kg_store
from ffdrive.kg.ppr import PprEngine, format_reasoning_path
from ffdrive.kg.rules import canonicalize_inverted_direction, validate_relation_candidate

if TYPE_CHECKING:
    from ffdrive.storage.relations import RelationsReport

KG_SOURCE = "kg"
MAX_SHARED_DOCS = 5  # an entity shared by more distinct documents than this is too broad for same_topic
MAX_PROJECTION_HOPS = 2
MAX_GRAPH_RECALL_THINGS = 25
DIRECT_SCORE_WEIGHT = 0.55
GRAPH_SCORE_WEIGHT = 0.45


@dataclass(slots=True)
class IngestStats:
    pieces_processed: int = 0
    exact_code_mentions: int = 0
    alias_match_mentions: int = 0
    entities_resolved: int = 0
    aliases_rejected: int = 0
    relations_accepted: int = 0
    relations_rejected: int = 0
    llm_malformed_drops: int = 0
    rejection_reasons: dict[str, int] = field(default_factory=dict)

    def record_rejection(self, reason: str) -> None:
        self.relations_rejected += 1
        self.rejection_reasons[reason] = self.rejection_reasons.get(reason, 0) + 1


def link_content_stage1(catalogue: Catalogue, content_id: int) -> IngestStats:
    """Deterministic Stage 1 (<2 ms, no LLM): bind exact_codes and boundary-match known aliases."""
    stats = IngestStats()
    with catalogue.transaction():
        kg_store.take_kg_lock(catalogue)
        pieces = kg_store.pieces_for_content(catalogue, content_id)
        if not pieces:
            return stats

        for piece_id, _, exact_codes in pieces:
            stats.pieces_processed += 1
            _bind_exact_codes(catalogue, piece_id, exact_codes, stats)

        alias_map = kg_store.load_alias_map(catalogue)
        if alias_map:
            for piece_id, body_text, _ in pieces:
                for tid in find_alias_matches_in_text(body_text, alias_map):
                    kg_store.add_mention(catalogue, piece_id, tid, "alias_match")
                    stats.alias_match_mentions += 1
    return stats


def reconcile_graph(catalogue: Catalogue) -> dict[str, int]:
    """Recompute link states/weights after version superseding or source deletion and prune orphans."""
    with catalogue.transaction():
        kg_store.take_kg_lock(catalogue)
        link_ids = kg_store.all_link_ids(catalogue)
        stats = kg_store.reconcile_links(catalogue, link_ids) if link_ids else {
            "active": 0, "replaced": 0, "dormant": 0, "pruned": 0,
        }
        pruned_things = kg_store.prune_orphan_things(catalogue)
        stats["pruned_things"] = len(pruned_things)
        return stats


def extract_pending_kg(
    catalogue: Catalogue,
    extractor: Extractor,
    *,
    batch_size: int = 25,
    content_id: int | None = None,
    may_continue: Callable[[], bool] | None = None,
) -> IngestStats:
    """Run Stage 2 LLM extraction outside DB transactions, then validate and persist grounded links."""
    stats = IngestStats()
    snapshots = kg_store.pending_kg_pieces(catalogue, limit=batch_size, content_id=content_id)
    if not snapshots:
        return stats

    completed: list[tuple[int, str, list[str]]] = []
    extractions: dict[int, ExtractionResult] = {}
    for pid, body_text, codes in snapshots:
        if may_continue is not None and not may_continue():
            break
        if body_text.strip():
            res = extractor.extract(body_text, exact_codes=codes)
            extractions[pid] = res
            stats.llm_malformed_drops += res.dropped_entities + res.dropped_relations
        else:
            extractions[pid] = ExtractionResult()
        completed.append((pid, body_text, codes))

    if not completed:
        return stats

    with catalogue.transaction():
        kg_store.take_kg_lock(catalogue)
        for pid, body_text, codes in completed:
            stats.pieces_processed += 1
            _apply_piece_extraction(catalogue, pid, body_text, codes, extractions[pid], stats)
        kg_store.mark_pieces_extracted(catalogue, [pid for pid, _, _ in completed])
    return stats


def _bind_exact_codes(
    catalogue: Catalogue,
    piece_id: int,
    exact_codes: list[str],
    stats: IngestStats,
    local_map: dict[str, ThingRow] | None = None,
) -> None:
    for code in exact_codes:
        cleaned = code.strip()
        if not cleaned:
            continue
        try:
            thing = kg_store.find_thing_by_alias(catalogue, cleaned)
            if thing is None:
                thing = kg_store.resolve_or_create_thing(catalogue, cleaned, infer_kind_for_exact_code(cleaned))
        except (NumberLockConflictError, AliasCollisionError, ValueError):
            stats.aliases_rejected += 1
            continue
        kg_store.add_mention(catalogue, piece_id, thing.id, "exact_code")
        if local_map is not None:
            local_map[normalize_alias(cleaned)] = thing
        stats.exact_code_mentions += 1


def _apply_piece_extraction(
    catalogue: Catalogue,
    piece_id: int,
    piece_text: str,
    exact_codes: list[str],
    extraction: ExtractionResult,
    stats: IngestStats,
) -> None:
    local_map: dict[str, ThingRow] = {}

    # Stage 2A: Disambiguate extracted typed entities with number-skeleton locks.
    for ent in extraction.entities:
        try:
            thing = kg_store.resolve_or_create_thing(catalogue, ent.name, ent.kind)
        except (NumberLockConflictError, AliasCollisionError, ValueError):
            stats.aliases_rejected += 1
            continue

        stats.entities_resolved += 1
        local_map[normalize_alias(ent.name)] = thing

        for raw_alias in ent.aliases:
            if not raw_alias.strip():
                continue
            try:
                kg_store.add_alias(catalogue, thing.id, raw_alias)
                local_map[normalize_alias(raw_alias)] = thing
            except (NumberLockConflictError, AliasCollisionError, ValueError):
                stats.aliases_rejected += 1

        kg_store.add_mention(catalogue, piece_id, thing.id, "extracted")

    # Refresh Stage 1A + 1B with any newly bound aliases.
    _bind_exact_codes(catalogue, piece_id, exact_codes, stats, local_map)
    alias_map = kg_store.load_alias_map(catalogue)
    for tid in find_alias_matches_in_text(piece_text, alias_map):
        kg_store.add_mention(catalogue, piece_id, tid, "alias_match")
        stats.alias_match_mentions += 1

    # Stage 2B: Validate relations through the 3 deterministic gates and upsert grounded evidence.
    for rel_cand in extraction.relations:
        try:
            src_norm = normalize_alias(rel_cand.source_name)
            tgt_norm = normalize_alias(rel_cand.target_name)
        except ValueError:
            stats.record_rejection("unresolved_endpoint")
            continue

        src_thing = local_map.get(src_norm) or kg_store.find_thing_by_alias(catalogue, rel_cand.source_name)
        tgt_thing = local_map.get(tgt_norm) or kg_store.find_thing_by_alias(catalogue, rel_cand.target_name)
        if src_thing is None or tgt_thing is None:
            stats.record_rejection("unresolved_endpoint")
            continue
        if src_thing.id == tgt_thing.id:
            stats.record_rejection("self_loop_rejected")
            continue

        src_kind: ThingKind = src_thing.kind
        tgt_kind: ThingKind = tgt_thing.kind
        normalized_rel, flipped = canonicalize_inverted_direction(rel_cand, src_kind, tgt_kind)
        if flipped:
            src_thing, tgt_thing = tgt_thing, src_thing
            src_kind, tgt_kind = tgt_kind, src_kind

        src_aliases = kg_store.raw_aliases_for_thing(catalogue, src_thing.id)
        tgt_aliases = kg_store.raw_aliases_for_thing(catalogue, tgt_thing.id)
        is_valid, reason = validate_relation_candidate(
            candidate=normalized_rel,
            source_kind=src_kind,
            target_kind=tgt_kind,
            piece_text=piece_text,
            source_aliases=src_aliases,
            target_aliases=tgt_aliases,
        )
        if not is_valid:
            stats.record_rejection(reason or "validation_failed")
            continue

        kg_store.upsert_link_evidence(
            catalogue,
            source_thing_id=src_thing.id,
            target_thing_id=tgt_thing.id,
            piece_id=piece_id,
            relation_kind=normalized_rel.relation_kind,
            confidence=normalized_rel.confidence,
            evidence_quote=normalized_rel.evidence_quote,
        )
        stats.relations_accepted += 1


def _principals_cover_pair(
    ev_principals: frozenset[str],
    acl_a: frozenset[str],
    acl_b: frozenset[str],
) -> bool:
    """Return True iff every viewer who can open BOTH `acl_a` and `acl_b` can also open `ev_principals`."""
    if not ev_principals:
        return False
    if "*" in ev_principals:
        return True
    if acl_a and "*" not in acl_a and acl_a <= ev_principals:
        return True
    if acl_b and "*" not in acl_b and acl_b <= ev_principals:
        return True
    return False


# --- projection into ffdrive's file relations (`kind="same_topic"`, `source="kg"`) -------------------------------------

def sync_kg_file_relations(catalogue: Catalogue, now: datetime) -> RelationsReport:
    """Project knowledge-graph links and specific shared entities onto scanned files as `same_topic`."""
    from ffdrive.processing.versions import documents_of  # keep top-level imports light
    from ffdrive.storage.relations import Relation, RelationsReport, has_source_relations, write_source_relations

    mentions_by_content = kg_store.active_content_mentions(catalogue)
    content_ids = set(mentions_by_content)
    files_by_content = kg_store.place_files_with_principals(catalogue, content_ids) if content_ids else {}
    active_contents = sorted(cid for cid in content_ids if files_by_content.get(cid))

    candidates_by_content_pair: dict[tuple[int, int], list[tuple[float, str, tuple[frozenset[str], ...]]]] = defaultdict(list)
    if len(active_contents) >= 2:
        doc_of = documents_of(catalogue, set(active_contents))
        all_tids = {tid for cid in active_contents for tid in mentions_by_content[cid]}
        edges = kg_store.active_graph_edges(catalogue)
        edge_principals = kg_store.active_edge_principals(catalogue) if edges else {}
        for edge in edges:
            all_tids.add(edge.thing_a_id)
            all_tids.add(edge.thing_b_id)
        things = kg_store.things_by_ids(catalogue, list(all_tids))
        thing_names = {tid: t.canonical_name for tid, t in things.items()}

        # 1. Cross-entity multi-hop links over active `thing_links` via bounded 2-hop traversal.
        if edges:
            ppr = PprEngine()
            contents_for_tid: dict[int, list[int]] = defaultdict(list)
            for cid in active_contents:
                for tid in mentions_by_content[cid]:
                    contents_for_tid[tid].append(cid)

            for cid in active_contents:
                hop_map = ppr.trace_bounded_hops(edges=edges, seeds=mentions_by_content[cid], max_hops=MAX_PROJECTION_HOPS)
                for tid, node in hop_map.items():
                    hop_acls = tuple(edge_principals.get(h.link_id, frozenset()) for h in node.hops)
                    if any(not acl for acl in hop_acls):
                        continue
                    geo_w = math.exp(sum(math.log(max(h.edge_weight, 1e-4)) for h in node.hops) / len(node.hops))
                    hop_factor = 1.0 if node.hop_distance == 1 else 0.85
                    strength = round(min(0.92, max(0.35, 0.50 + 0.42 * geo_w * hop_factor)), 2)
                    evidence = format_reasoning_path(node, thing_names)
                    for other_cid in contents_for_tid.get(tid, ()):
                        if doc_of[cid] == doc_of[other_cid]:
                            continue
                        pair = (min(cid, other_cid), max(cid, other_cid))
                        candidates_by_content_pair[pair].append((strength, evidence, hop_acls))

        # 2. Specific shared Stage-2 entities (`product`, `part`, `project`, `topic`), capped at MAX_SHARED_DOCS.
        extracted_principals = kg_store.extracted_thing_principals(catalogue)
        linked_principals: dict[int, set[str]] = defaultdict(set)
        for edge in edges:
            ep = edge_principals.get(edge.link_id, frozenset())
            if ep:
                linked_principals[edge.thing_a_id].update(ep)
                linked_principals[edge.thing_b_id].update(ep)
        confirmed_principals: dict[int, frozenset[str]] = {}
        for tid in set(extracted_principals) | set(linked_principals):
            confirmed_principals[tid] = frozenset(extracted_principals.get(tid, frozenset()) | linked_principals.get(tid, set()))

        wrong = kg_store.wrong_pairs(catalogue)
        docs_by_tid: dict[int, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
        for cid in active_contents:
            for tid in mentions_by_content[cid]:
                if tid not in confirmed_principals:
                    continue
                thing = things.get(tid)
                if thing is None or thing.kind in ("doc_code", "person"):
                    continue
                docs_by_tid[tid][doc_of[cid]].append(cid)

        for tid, doc_groups in docs_by_tid.items():
            if not (2 <= len(doc_groups) <= MAX_SHARED_DOCS):
                continue
            thing = things[tid]
            strength = 0.72 if thing.kind in ("product", "project", "topic") else 0.65
            evidence = f"shared {thing.canonical_name}"
            req_acl = (confirmed_principals[tid],)
            for (_, cids_a), (_, cids_b) in combinations(sorted(doc_groups.items()), 2):
                for cid_a in cids_a:
                    for cid_b in cids_b:
                        if wrong and any(
                            (min(ta, tb), max(ta, tb)) in wrong
                            for ta in mentions_by_content[cid_a]
                            for tb in mentions_by_content[cid_b]
                            if ta != tb
                        ):
                            continue
                        pair = (min(cid_a, cid_b), max(cid_a, cid_b))
                        candidates_by_content_pair[pair].append((strength, evidence, req_acl))

    found: dict[tuple[int, int, str], Relation] = {}
    for (cid_a, cid_b), candidates in candidates_by_content_pair.items():
        candidates.sort(key=lambda item: item[0], reverse=True)
        for file_a, acl_a in files_by_content.get(cid_a, ()):
            for file_b, acl_b in files_by_content.get(cid_b, ()):
                if file_a == file_b:
                    continue
                chosen = next(
                    (
                        (strength, evidence)
                        for strength, evidence, req_acls in candidates
                        if all(_principals_cover_pair(ep, acl_a, acl_b) for ep in req_acls)
                    ),
                    None,
                )
                if chosen is None:
                    continue
                rel = Relation(file_a, file_b, "same_topic", chosen[0], chosen[1]).stored()
                key = (rel.from_file, rel.to_file, rel.kind)
                if key not in found or found[key].strength < rel.strength:
                    found[key] = rel

    if not found and not has_source_relations(catalogue, KG_SOURCE):
        return RelationsReport(0, 0, 0)
    with catalogue.transaction():
        kg_store.take_kg_lock(catalogue)
        return write_source_relations(catalogue, KG_SOURCE, found.values(), now)


# --- multi-hop expansion in search_pieces() ---------------------------------------------------------------------------

def expand_ranked_with_graph(
    catalogue: Catalogue,
    query: str,
    ranked: list[tuple[int, float]],
    allowed: list[str],
    filters: SearchFilters,
    steps: list[dict],
) -> list[tuple[int, float]]:
    """Expand direct hybrid hits with multi-hop PPR passages when caller-accessible knowledge-graph edges exist."""
    edges = kg_store.active_graph_edges_for_principals(catalogue, allowed)
    if not edges:
        return ranked

    started = time.monotonic()
    cleaned_query = query.strip()
    if not cleaned_query:
        return ranked

    alias_map = kg_store.load_alias_map(catalogue)
    lexical_seeds = find_alias_matches_in_text(cleaned_query, alias_map)

    if lexical_seeds:
        seed_weights = {tid: 1.2 for tid in lexical_seeds}
    else:
        top_direct = ranked[:10]
        if not top_direct:
            return ranked
        max_score = max((s for _, s in top_direct), default=0.0)
        if max_score <= 0.0:
            return ranked
        piece_things = kg_store.thing_ids_for_pieces(catalogue, [pid for pid, _ in top_direct])
        seed_weights = {}
        for pid, score in top_direct:
            mentioned = piece_things.get(pid, [])
            if not mentioned:
                continue
            contrib = (score / max_score) / math.sqrt(len(mentioned))
            for tid in mentioned:
                seed_weights[tid] = seed_weights.get(tid, 0.0) + contrib

    if not seed_weights:
        return ranked

    ppr_map = PprEngine().run(edges=edges, seed_weights=seed_weights)
    hop_nodes = sorted(
        (n for n in ppr_map.values() if n.hop_distance >= 1),
        key=lambda n: (n.ppr_score, -n.hop_distance, -n.thing_id),
        reverse=True,
    )[:MAX_GRAPH_RECALL_THINGS]
    if not hop_nodes:
        return ranked

    graph_pairs = kg_store.accessible_pieces_for_things(
        catalogue,
        [n.thing_id for n in hop_nodes],
        allowed,
        places=filters.places,
        kinds=filters.kinds,
        after=filters.after,
        before=filters.before,
    )
    if not graph_pairs:
        return ranked

    direct_by_pid = dict(ranked)
    graph_pids = {pid for pid, _ in graph_pairs}
    visible_hop_tids = {tid for _, tid in graph_pairs}
    added_count = len(graph_pids - set(direct_by_pid))
    all_pids = list(dict.fromkeys([*(pid for pid, _ in ranked), *sorted(graph_pids)]))
    cand_things = kg_store.thing_ids_for_pieces(catalogue, all_pids)

    raw_graph: dict[int, float] = {}
    for pid in all_pids:
        raw_graph[pid] = sum(ppr_map[tid].ppr_score for tid in cand_things.get(pid, ()) if tid in ppr_map)

    max_direct = max(direct_by_pid.values(), default=0.0)
    max_graph = max(raw_graph.values(), default=0.0)
    if max_direct <= 0.0 and max_graph <= 0.0:
        return ranked

    scored: list[tuple[float, float, float, int]] = []
    for pid in all_pids:
        norm_d = (direct_by_pid[pid] / max_direct) if (pid in direct_by_pid and max_direct > 0.0) else 0.0
        norm_g = (raw_graph[pid] / max_graph) if max_graph > 0.0 else 0.0
        if norm_d <= 0.0 and norm_g <= 0.0:
            continue
        final_s = round(DIRECT_SCORE_WEIGHT * norm_d + GRAPH_SCORE_WEIGHT * norm_g, 6)
        scored.append((final_s, norm_g, norm_d, pid))

    scored.sort(key=lambda item: (item[0], item[1], item[2], -item[3]), reverse=True)

    chosen_node = next((n for n in hop_nodes if n.thing_id in visible_hop_tids), hop_nodes[0])
    path_tids: set[int] = {chosen_node.thing_id}
    for hop in chosen_node.hops:
        path_tids.add(hop.from_thing_id)
        path_tids.add(hop.to_thing_id)
    thing_names = {tid: t.canonical_name for tid, t in kg_store.things_by_ids(catalogue, list(path_tids)).items()}
    sample_chain = format_reasoning_path(chosen_node, thing_names)
    ms = round((time.monotonic() - started) * 1000)
    steps.append({
        "step": "graph",
        "detail": (
            f"Knowledge graph: expanded via {sample_chain}; "
            f"{added_count} related {'passage' if added_count == 1 else 'passages'} added in {ms} ms"
        ),
        "added": added_count,
        "ms": ms,
    })
    return [(pid, final_s) for final_s, _, _, pid in scored]


# --- background Stage 2 worker ----------------------------------------------------------------------------------------

class KgWorker:
    """Extracts entities and grounded relations in the background when the job queue is idle."""

    def __init__(
        self,
        database_url: str,
        extractor: Extractor,
        *,
        may_run: Callable[[], bool] = lambda: True,
        batch_size: int = 10,
    ) -> None:
        self.database_url = database_url
        self.extractor = extractor
        self.may_run = may_run
        self.batch_size = batch_size
        self.last_error: str | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="ffdrive-kg", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _loop(self) -> None:
        catalogue: Catalogue | None = None
        while not self._stop.is_set():
            wait = 5.0
            if not self.may_run():
                self._stop.wait(2.0)
                continue
            try:
                if catalogue is None:
                    catalogue = Catalogue.connect(self.database_url)
                stats = extract_pending_kg(
                    catalogue,
                    self.extractor,
                    batch_size=self.batch_size,
                    may_continue=lambda: not self._stop.is_set() and self.may_run(),
                )
                if stats.pieces_processed > 0:
                    sync_kg_file_relations(catalogue, datetime.now(UTC))
                    wait = 0.5  # keep draining while pieces remain
                self.last_error = None
            except Exception as error:  # Ollama or Postgres may be offline; back off quietly
                self.last_error = f"{type(error).__name__}: {error}"
                wait = 15.0
                if catalogue is not None:
                    catalogue.close()
                    catalogue = None
            self._stop.wait(wait)
        if catalogue is not None:
            catalogue.close()
