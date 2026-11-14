"""SQL operations for the industrial knowledge graph: entity resolution with number locks,
mention bridging, Noisy-OR reference-counted links, ACL-safe version reconciliation, and curation.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import date

from psycopg.types.json import Jsonb

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.number_lock import (
    MENTION_SOURCE_RANK,
    AliasCollisionError,
    AuditAction,
    GraphEdge,
    LinkCuration,
    MentionSource,
    RelationKind,
    ThingKind,
    ThingRow,
    assert_number_locks_compatible,
    extract_number_lock,
    normalize_alias,
)

# An evidence piece remains active in the graph when its content is still accessible to at least one viewer and is not
# superseded by a newer content whose viewer list covers everyone who could open the older content (so a restricted
# Rev C never zeroes out a public Rev B's graph links).
_EVIDENCE_ACTIVE = (
    "(COALESCE(cardinality(ca_old.allowed_principals), 0) > 0 "
    "AND (p.superseded_in IS NULL "
    "OR ('*' = ANY(COALESCE(ca_old.allowed_principals, '{}')) "
    "    AND NOT ('*' = ANY(COALESCE(ca_new.allowed_principals, '{}')))) "
    "OR (NOT ('*' = ANY(COALESCE(ca_new.allowed_principals, '{}'))) "
    "    AND NOT (COALESCE(ca_old.allowed_principals, '{}') <@ COALESCE(ca_new.allowed_principals, '{}')))))"
)


def compute_noisy_or_weight(confidences: Sequence[float]) -> float:
    """Aggregate independent active evidence confidences via Noisy-OR: w = 1 - prod(1 - c_i)."""
    if not confidences:
        return 0.0
    complement = 1.0
    for conf in confidences:
        complement *= 1.0 - min(max(float(conf), 0.0), 0.9999)
    return round(1.0 - complement, 6)


def take_kg_lock(catalogue: Catalogue) -> None:
    """Serialize background knowledge-graph extraction and reconciliation inside a transaction."""
    catalogue.connection.execute("SELECT pg_advisory_xact_lock(hashtext('ffdrive-kg'))")


def log_audit(
    catalogue: Catalogue,
    action: AuditAction,
    actor: str,
    target_id: int | None = None,
    detail: dict | None = None,
) -> int:
    return catalogue.connection.execute(
        "INSERT INTO kg_audit_log (actor, action, target_id, detail) VALUES (%s, %s, %s, %s) RETURNING id",
        (actor, action, target_id, Jsonb(detail or {})),
    ).fetchone()[0]


# --- entities & aliases -----------------------------------------------------------------------------------------------

def find_thing_by_alias(catalogue: Catalogue, raw_name: str) -> ThingRow | None:
    norm = normalize_alias(raw_name)
    row = catalogue.connection.execute(
        "SELECT t.id, t.canonical_name, t.kind, t.number_lock "
        "FROM thing_aliases a JOIN things t ON t.id = a.thing_id WHERE a.alias_norm = %s",
        (norm,),
    ).fetchone()
    return ThingRow(*row) if row else None


def get_thing(catalogue: Catalogue, thing_id: int) -> ThingRow | None:
    row = catalogue.connection.execute(
        "SELECT id, canonical_name, kind, number_lock FROM things WHERE id = %s",
        (thing_id,),
    ).fetchone()
    return ThingRow(*row) if row else None


def things_by_ids(catalogue: Catalogue, thing_ids: Sequence[int]) -> dict[int, ThingRow]:
    if not thing_ids:
        return {}
    ids = sorted({int(tid) for tid in thing_ids})
    rows = catalogue.connection.execute(
        "SELECT id, canonical_name, kind, number_lock FROM things WHERE id = ANY(%s)",
        (ids,),
    ).fetchall()
    return {row[0]: ThingRow(*row) for row in rows}


def load_alias_map(catalogue: Catalogue) -> dict[str, int]:
    rows = catalogue.connection.execute("SELECT alias_norm, thing_id FROM thing_aliases").fetchall()
    return {norm: tid for norm, tid in rows}


def raw_aliases_for_thing(catalogue: Catalogue, thing_id: int) -> list[str]:
    return [
        row[0]
        for row in catalogue.connection.execute(
            "SELECT raw_alias FROM thing_aliases WHERE thing_id = %s ORDER BY alias_norm",
            (thing_id,),
        )
    ]


def resolve_or_create_thing(
    catalogue: Catalogue,
    canonical_name: str,
    kind: ThingKind,
    aliases: Iterable[str] = (),
) -> ThingRow:
    """Resolve an existing entity by normalized alias or create a new one, enforcing number locks."""
    cleaned = canonical_name.strip()
    if not cleaned:
        raise ValueError("canonical_name cannot be empty.")

    candidate_lock = extract_number_lock(cleaned)
    existing = find_thing_by_alias(catalogue, cleaned)

    if existing is not None:
        assert_number_locks_compatible(
            candidate_lock, existing.number_lock, label_a=cleaned, label_b=existing.canonical_name
        )
        if existing.kind != "topic" and existing.number_lock is None and candidate_lock is not None:
            catalogue.connection.execute(
                "UPDATE things SET number_lock = %s, updated_at = now() WHERE id = %s",
                (candidate_lock, existing.id),
            )
            existing = ThingRow(existing.id, existing.canonical_name, existing.kind, candidate_lock)
        thing = existing
    else:
        row = catalogue.connection.execute(
            "INSERT INTO things (canonical_name, kind, number_lock) VALUES (%s, %s, %s) "
            "ON CONFLICT (canonical_name) DO UPDATE SET updated_at = things.updated_at "
            "RETURNING id, canonical_name, kind, number_lock",
            (cleaned, kind, candidate_lock),
        ).fetchone()
        thing = ThingRow(*row)
        assert_number_locks_compatible(
            candidate_lock, thing.number_lock, label_a=cleaned, label_b=thing.canonical_name
        )
        catalogue.connection.execute(
            "INSERT INTO thing_aliases (alias_norm, thing_id, raw_alias) VALUES (%s, %s, %s) "
            "ON CONFLICT (alias_norm) DO NOTHING",
            (normalize_alias(cleaned), thing.id, cleaned),
        )

    for extra in aliases:
        if extra and extra.strip():
            add_alias(catalogue, thing.id, extra.strip())

    return get_thing(catalogue, thing.id) or thing


def add_alias(
    catalogue: Catalogue,
    thing_id: int,
    raw_alias: str,
    *,
    force_number_lock: bool = False,
) -> str:
    """Bind a surface alias to `thing_id` after verifying number-lock compatibility and uniqueness."""
    thing = get_thing(catalogue, thing_id)
    if thing is None:
        raise LookupError(f"Thing id={thing_id} not found.")

    cleaned = raw_alias.strip()
    norm = normalize_alias(cleaned)
    alias_lock = extract_number_lock(cleaned)

    if not force_number_lock:
        assert_number_locks_compatible(
            alias_lock, thing.number_lock, label_a=cleaned, label_b=thing.canonical_name
        )

    existing = catalogue.connection.execute(
        "SELECT thing_id FROM thing_aliases WHERE alias_norm = %s",
        (norm,),
    ).fetchone()
    if existing is not None:
        if existing[0] == thing.id:
            return norm
        other = get_thing(catalogue, existing[0])
        other_name = other.canonical_name if other else str(existing[0])
        raise AliasCollisionError(f"Alias {cleaned!r} ({norm!r}) is already bound to Thing {other_name!r}.")

    if thing.kind != "topic" and thing.number_lock is None and alias_lock is not None and not force_number_lock:
        catalogue.connection.execute(
            "UPDATE things SET number_lock = %s, updated_at = now() WHERE id = %s",
            (alias_lock, thing.id),
        )

    catalogue.connection.execute(
        "INSERT INTO thing_aliases (alias_norm, thing_id, raw_alias) VALUES (%s, %s, %s)",
        (norm, thing.id, cleaned),
    )
    return norm


# --- mentions & extraction queue --------------------------------------------------------------------------------------

def add_mention(catalogue: Catalogue, piece_id: int, thing_id: int, source: MentionSource) -> None:
    """Record that `piece_id` mentions `thing_id`, keeping whichever MentionSource has higher priority."""
    existing = catalogue.connection.execute(
        "SELECT source FROM piece_mentions WHERE piece_id = %s AND thing_id = %s",
        (piece_id, thing_id),
    ).fetchone()
    if existing is not None:
        if MENTION_SOURCE_RANK[source] > MENTION_SOURCE_RANK[existing[0]]:
            catalogue.connection.execute(
                "UPDATE piece_mentions SET source = %s WHERE piece_id = %s AND thing_id = %s",
                (source, piece_id, thing_id),
            )
        return
    catalogue.connection.execute(
        "INSERT INTO piece_mentions (piece_id, thing_id, source) SELECT %s, %s, %s "
        "WHERE EXISTS (SELECT 1 FROM pieces WHERE id = %s) ON CONFLICT (piece_id, thing_id) DO NOTHING",
        (piece_id, thing_id, source, piece_id),
    )


def clear_exact_code_mentions_for_contents(catalogue: Catalogue, content_ids: Iterable[int]) -> int:
    """Remove stale `exact_code` mentions on `content_ids` before refreshing piece headers."""
    ids = sorted({int(cid) for cid in content_ids})
    if not ids:
        return 0
    return catalogue.connection.execute(
        "DELETE FROM piece_mentions pm USING pieces p "
        "WHERE pm.piece_id = p.id AND p.content_id = ANY(%s) AND pm.source = 'exact_code'",
        (ids,),
    ).rowcount


def pieces_for_content(catalogue: Catalogue, content_id: int) -> list[tuple[int, str, list[str]]]:
    """Return `(piece_id, body_text, exact_codes)` for every piece of `content_id`."""
    rows = catalogue.connection.execute(
        "SELECT id, trim(both E'\\n ' from (slide_text || E'\\n' || spoken_text)), exact_codes "
        "FROM pieces WHERE content_id = %s ORDER BY ordinal",
        (content_id,),
    ).fetchall()
    return [(pid, body, list(codes)) for pid, body, codes in rows]


def pending_kg_pieces(
    catalogue: Catalogue,
    limit: int = 25,
    content_id: int | None = None,
) -> list[tuple[int, str, list[str]]]:
    """Return unextracted `(piece_id, body_text, exact_codes)` rows ordered by id."""
    rows = catalogue.connection.execute(
        "SELECT id, trim(both E'\\n ' from (slide_text || E'\\n' || spoken_text)), exact_codes "
        "FROM pieces WHERE kg_extracted_at IS NULL AND (%s::bigint IS NULL OR content_id = %s) "
        "ORDER BY id LIMIT %s",
        (content_id, content_id, limit),
    ).fetchall()
    return [(pid, body, list(codes)) for pid, body, codes in rows]


def mark_pieces_extracted(catalogue: Catalogue, piece_ids: Sequence[int]) -> int:
    if not piece_ids:
        return 0
    return catalogue.connection.execute(
        "UPDATE pieces SET kg_extracted_at = now() WHERE id = ANY(%s)",
        (list(piece_ids),),
    ).rowcount


# --- links, reconciliation & curation ---------------------------------------------------------------------------------

def upsert_link_evidence(
    catalogue: Catalogue,
    source_thing_id: int,
    target_thing_id: int,
    piece_id: int,
    relation_kind: RelationKind,
    confidence: float = 0.8,
    evidence_quote: str | None = None,
    mention_source: MentionSource = "extracted",
) -> int:
    """Upsert per-piece grounded evidence on the canonical undirected pair and reconcile its weight."""
    if source_thing_id == target_thing_id:
        raise ValueError("Self-loop link is not allowed.")
    if not (0.0 < confidence <= 1.0):
        raise ValueError(f"Confidence must be in (0.0, 1.0], got {confidence}.")

    add_mention(catalogue, piece_id, source_thing_id, mention_source)
    add_mention(catalogue, piece_id, target_thing_id, mention_source)

    thing_a_id, thing_b_id = (
        (source_thing_id, target_thing_id)
        if source_thing_id < target_thing_id
        else (target_thing_id, source_thing_id)
    )
    is_forward = source_thing_id == thing_a_id

    link_id = catalogue.connection.execute(
        "INSERT INTO thing_links (thing_a_id, thing_b_id, dominant_relation, is_forward) "
        "VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (thing_a_id, thing_b_id) DO UPDATE SET updated_at = now() "
        "RETURNING id",
        (thing_a_id, thing_b_id, relation_kind, is_forward),
    ).fetchone()[0]

    catalogue.connection.execute(
        "INSERT INTO link_evidence (link_id, piece_id, relation_kind, is_forward, confidence, evidence_quote) "
        "SELECT %s, %s, %s, %s, %s, %s WHERE EXISTS (SELECT 1 FROM pieces WHERE id = %s) "
        "ON CONFLICT (link_id, piece_id) DO UPDATE SET "
        "  relation_kind = CASE WHEN EXCLUDED.confidence >= link_evidence.confidence "
        "                       THEN EXCLUDED.relation_kind ELSE link_evidence.relation_kind END, "
        "  is_forward = CASE WHEN EXCLUDED.confidence >= link_evidence.confidence "
        "                    THEN EXCLUDED.is_forward ELSE link_evidence.is_forward END, "
        "  evidence_quote = CASE WHEN EXCLUDED.confidence >= link_evidence.confidence "
        "                             AND EXCLUDED.evidence_quote IS NOT NULL "
        "                        THEN EXCLUDED.evidence_quote ELSE link_evidence.evidence_quote END, "
        "  confidence = GREATEST(link_evidence.confidence, EXCLUDED.confidence)",
        (link_id, piece_id, relation_kind, is_forward, confidence, evidence_quote, piece_id),
    )
    reconcile_links(catalogue, [link_id])
    return link_id


def reconcile_links(
    catalogue: Catalogue,
    link_ids: Iterable[int],
    *,
    actor: str = "ffdrive",
) -> dict[str, int]:
    """Recompute active evidence counts, Noisy-OR weights, version replacement, and 0-evidence pruning."""
    target_ids = sorted({int(lid) for lid in link_ids})
    stats = {"active": 0, "replaced": 0, "dormant": 0, "pruned": 0}
    if not target_ids:
        return stats

    links = catalogue.connection.execute(
        "SELECT id, thing_a_id, thing_b_id, dominant_relation, is_forward, state, curation "
        "FROM thing_links WHERE id = ANY(%s) ORDER BY id",
        (target_ids,),
    ).fetchall()
    if not links:
        return stats

    ev_rows = catalogue.connection.execute(
        f"SELECT le.link_id, le.piece_id, le.relation_kind, le.is_forward, le.confidence, {_EVIDENCE_ACTIVE} "
        "FROM link_evidence le "
        "JOIN pieces p ON p.id = le.piece_id "
        "LEFT JOIN content_access ca_old ON ca_old.content_id = p.content_id "
        "LEFT JOIN content_access ca_new ON ca_new.content_id = p.superseded_in "
        "WHERE le.link_id = ANY(%s)",
        (target_ids,),
    ).fetchall()

    grouped: dict[int, list[tuple[int, str, bool, float, bool]]] = {lid: [] for lid in target_ids}
    for lid, pid, rel_kind, is_fwd, conf, is_active in ev_rows:
        grouped[lid].append((pid, rel_kind, is_fwd, float(conf), bool(is_active)))

    for lid, a_id, b_id, dom_rel, dom_fwd, prev_state, curation in links:
        items = grouped.get(lid, [])
        total_count = len(items)
        active_evs = [item for item in items if item[4]]
        active_count = len(active_evs)

        candidates = active_evs if active_evs else items
        if candidates:
            best = max(candidates, key=lambda x: (x[3], x[0]))
            dom_rel, dom_fwd = best[1], best[2]

        if curation == "wrong":
            state, weight = "dormant", 0.0
            stats["dormant"] += 1
        elif curation == "confirmed":
            if active_count > 0:
                state = "active"
                weight = max(compute_noisy_or_weight([x[3] for x in active_evs]), 0.95)
                stats["active"] += 1
            elif total_count > 0:
                state, weight = "replaced", 0.0
                stats["replaced"] += 1
                if prev_state == "active":
                    log_audit(catalogue, "version_replace", actor, lid, {"thing_a_id": a_id, "thing_b_id": b_id})
            else:
                state, weight = "dormant", 0.0
                stats["dormant"] += 1
        else:  # auto
            if active_count > 0:
                state = "active"
                weight = compute_noisy_or_weight([x[3] for x in active_evs])
                stats["active"] += 1
            elif total_count > 0:
                state, weight = "replaced", 0.0
                stats["replaced"] += 1
                if prev_state == "active":
                    log_audit(catalogue, "version_replace", actor, lid, {"thing_a_id": a_id, "thing_b_id": b_id})
            else:
                catalogue.connection.execute("DELETE FROM thing_links WHERE id = %s", (lid,))
                stats["pruned"] += 1
                log_audit(catalogue, "orphan_prune", actor, lid, {"thing_a_id": a_id, "thing_b_id": b_id})
                continue

        catalogue.connection.execute(
            "UPDATE thing_links SET dominant_relation = %s, is_forward = %s, state = %s, "
            "active_evidence_count = %s, weight = %s, updated_at = now() WHERE id = %s",
            (dom_rel, dom_fwd, state, active_count, weight, lid),
        )

    return stats


def all_link_ids(catalogue: Catalogue) -> list[int]:
    return [row[0] for row in catalogue.connection.execute("SELECT id FROM thing_links ORDER BY id")]


def prune_orphan_things(
    catalogue: Catalogue,
    candidate_thing_ids: Iterable[int] | None = None,
    *,
    actor: str = "ffdrive",
) -> list[int]:
    """Delete things that have zero piece_mentions and zero thing_links."""
    if candidate_thing_ids is None:
        rows = catalogue.connection.execute(
            "SELECT t.id, t.canonical_name FROM things t "
            "WHERE NOT EXISTS (SELECT 1 FROM piece_mentions pm WHERE pm.thing_id = t.id) "
            "  AND NOT EXISTS (SELECT 1 FROM thing_links tl WHERE tl.thing_a_id = t.id OR tl.thing_b_id = t.id) "
            "ORDER BY t.id"
        ).fetchall()
    else:
        ids = sorted({int(tid) for tid in candidate_thing_ids})
        if not ids:
            return []
        rows = catalogue.connection.execute(
            "SELECT t.id, t.canonical_name FROM things t "
            "WHERE t.id = ANY(%s) "
            "  AND NOT EXISTS (SELECT 1 FROM piece_mentions pm WHERE pm.thing_id = t.id) "
            "  AND NOT EXISTS (SELECT 1 FROM thing_links tl WHERE tl.thing_a_id = t.id OR tl.thing_b_id = t.id) "
            "ORDER BY t.id",
            (ids,),
        ).fetchall()

    if not rows:
        return []
    pruned = [row[0] for row in rows]
    for tid, name in rows:
        log_audit(catalogue, "orphan_prune", actor, tid, {"entity": "thing", "canonical_name": name})
    catalogue.connection.execute("DELETE FROM things WHERE id = ANY(%s)", (pruned,))
    return pruned


def set_link_curation(
    catalogue: Catalogue,
    link_id: int,
    curation: LinkCuration,
    *,
    actor: str,
    reason: str | None = None,
) -> int | None:
    """Set curation state on `link_id` and reconcile; returns None if reset to auto with 0 evidence."""
    with catalogue.transaction():
        take_kg_lock(catalogue)
        row = catalogue.connection.execute(
            "UPDATE thing_links SET curation = %s, updated_at = now() WHERE id = %s RETURNING thing_a_id, thing_b_id",
            (curation, link_id),
        ).fetchone()
        if row is None:
            raise LookupError(f"ThingLink id={link_id} not found.")
        action_map: dict[str, AuditAction] = {
            "wrong": "mark_wrong",
            "confirmed": "confirm_link",
            "auto": "reset_link_auto",
        }
        log_audit(
            catalogue,
            action_map[curation],
            actor,
            link_id,
            {"thing_a_id": row[0], "thing_b_id": row[1], "reason": reason},
        )
        reconcile_links(catalogue, [link_id], actor=actor)
        exists = catalogue.connection.execute("SELECT id FROM thing_links WHERE id = %s", (link_id,)).fetchone()
        return exists[0] if exists else None


def mark_pair_wrong(
    catalogue: Catalogue,
    thing_id_1: int,
    thing_id_2: int,
    *,
    actor: str,
    reason: str | None = None,
) -> int:
    """Create or update a permanent WRONG tombstone blocking an entity pair from graph reasoning."""
    if thing_id_1 == thing_id_2:
        raise ValueError("Cannot mark self-pair as wrong.")
    a_id, b_id = (thing_id_1, thing_id_2) if thing_id_1 < thing_id_2 else (thing_id_2, thing_id_1)
    with catalogue.transaction():
        take_kg_lock(catalogue)
        existing = catalogue.connection.execute(
            "SELECT id FROM thing_links WHERE thing_a_id = %s AND thing_b_id = %s",
            (a_id, b_id),
        ).fetchone()
        if existing is None:
            lid = catalogue.connection.execute(
                "INSERT INTO thing_links (thing_a_id, thing_b_id, dominant_relation, is_forward, state, curation, "
                "active_evidence_count, weight) VALUES (%s, %s, 'depends_on', TRUE, 'dormant', 'wrong', 0, 0.0) "
                "RETURNING id",
                (a_id, b_id),
            ).fetchone()[0]
            log_audit(catalogue, "mark_wrong", actor, lid, {"thing_a_id": a_id, "thing_b_id": b_id, "reason": reason})
            return lid
        res = set_link_curation(catalogue, existing[0], "wrong", actor=actor, reason=reason)
        assert res is not None
        return res


def merge_things(
    catalogue: Catalogue,
    source_id: int,
    target_id: int,
    *,
    actor: str,
    force_number_lock: bool = False,
) -> ThingRow:
    """Merge `source_id` into `target_id`, validating number locks and folding aliases, mentions, and links."""
    if source_id == target_id:
        raise ValueError("Cannot merge a Thing into itself.")
    with catalogue.transaction():
        take_kg_lock(catalogue)
        source = get_thing(catalogue, source_id)
        target = get_thing(catalogue, target_id)
        if source is None or target is None:
            raise LookupError(f"Thing not found (source={source_id}, target={target_id}).")

        if not force_number_lock:
            assert_number_locks_compatible(
                source.number_lock, target.number_lock, label_a=source.canonical_name, label_b=target.canonical_name
            )

        if target.kind != "topic" and target.number_lock is None and source.number_lock is not None:
            catalogue.connection.execute(
                "UPDATE things SET number_lock = %s, updated_at = now() WHERE id = %s",
                (source.number_lock, target_id),
            )

        # 1. Migrate aliases
        catalogue.connection.execute(
            "UPDATE thing_aliases SET thing_id = %s WHERE thing_id = %s",
            (target_id, source_id),
        )

        # 2. Merge piece_mentions keeping higher MentionSource priority
        src_mentions = catalogue.connection.execute(
            "SELECT piece_id, source FROM piece_mentions WHERE thing_id = %s",
            (source_id,),
        ).fetchall()
        for pid, src_kind in src_mentions:
            add_mention(catalogue, pid, target_id, src_kind)
        catalogue.connection.execute("DELETE FROM piece_mentions WHERE thing_id = %s", (source_id,))

        # 3. Fold thing_links & link_evidence
        curation_priority = {"auto": 0, "confirmed": 1, "wrong": 2}
        affected_link_ids: set[int] = set()
        src_links = catalogue.connection.execute(
            "SELECT id, thing_a_id, thing_b_id, dominant_relation, state, curation "
            "FROM thing_links WHERE thing_a_id = %s OR thing_b_id = %s",
            (source_id, source_id),
        ).fetchall()

        for old_id, old_a, old_b, dom_rel, old_state, old_curation in src_links:
            other_id = old_b if old_a == source_id else old_a
            if other_id == target_id:
                catalogue.connection.execute("DELETE FROM thing_links WHERE id = %s", (old_id,))
                continue

            new_a, new_b = (target_id, other_id) if target_id < other_id else (other_id, target_id)
            dest_row = catalogue.connection.execute(
                "SELECT id, curation FROM thing_links WHERE thing_a_id = %s AND thing_b_id = %s",
                (new_a, new_b),
            ).fetchone()

            if dest_row is None:
                dest_id = catalogue.connection.execute(
                    "INSERT INTO thing_links (thing_a_id, thing_b_id, dominant_relation, is_forward, state, curation, "
                    "active_evidence_count, weight) VALUES (%s, %s, %s, TRUE, %s, %s, 0, 0.0) RETURNING id",
                    (new_a, new_b, dom_rel, old_state, old_curation),
                ).fetchone()[0]
            else:
                dest_id, dest_curation = dest_row
                if curation_priority[old_curation] > curation_priority[dest_curation]:
                    catalogue.connection.execute(
                        "UPDATE thing_links SET curation = %s, updated_at = now() WHERE id = %s",
                        (old_curation, dest_id),
                    )

            evs = catalogue.connection.execute(
                "SELECT piece_id, relation_kind, is_forward, confidence, evidence_quote "
                "FROM link_evidence WHERE link_id = %s",
                (old_id,),
            ).fetchall()
            for pid, rel_kind, is_fwd, conf, quote in evs:
                orig_head = old_a if is_fwd else old_b
                new_head = target_id if orig_head == source_id else orig_head
                new_fwd = new_head == new_a
                catalogue.connection.execute(
                    "INSERT INTO link_evidence (link_id, piece_id, relation_kind, is_forward, confidence, evidence_quote) "
                    "VALUES (%s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (link_id, piece_id) DO UPDATE SET "
                    "  relation_kind = CASE WHEN EXCLUDED.confidence > link_evidence.confidence "
                    "                       THEN EXCLUDED.relation_kind ELSE link_evidence.relation_kind END, "
                    "  is_forward = CASE WHEN EXCLUDED.confidence > link_evidence.confidence "
                    "                    THEN EXCLUDED.is_forward ELSE link_evidence.is_forward END, "
                    "  evidence_quote = CASE WHEN EXCLUDED.confidence > link_evidence.confidence "
                    "                        THEN EXCLUDED.evidence_quote ELSE link_evidence.evidence_quote END, "
                    "  confidence = GREATEST(link_evidence.confidence, EXCLUDED.confidence)",
                    (dest_id, pid, rel_kind, new_fwd, conf, quote),
                )

            catalogue.connection.execute("DELETE FROM thing_links WHERE id = %s", (old_id,))
            affected_link_ids.add(dest_id)

        catalogue.connection.execute("DELETE FROM things WHERE id = %s", (source_id,))
        if affected_link_ids:
            reconcile_links(catalogue, affected_link_ids, actor=actor)
        log_audit(
            catalogue,
            "merge_things",
            actor,
            target_id,
            {
                "source_id": source.id,
                "source_name": source.canonical_name,
                "source_number_lock": source.number_lock,
                "force_number_lock": force_number_lock,
            },
        )
        updated = get_thing(catalogue, target_id)
        assert updated is not None
        return updated


# --- graph reads for PPR & file-relation projection -------------------------------------------------------------------

def active_graph_edges(catalogue: Catalogue) -> list[GraphEdge]:
    """Load all active, non-tombstoned edges with positive weight."""
    rows = catalogue.connection.execute(
        "SELECT id, thing_a_id, thing_b_id, dominant_relation, is_forward, state, curation, "
        "active_evidence_count, weight FROM thing_links "
        "WHERE state = 'active' AND curation <> 'wrong' AND weight > 0.0 ORDER BY id"
    ).fetchall()
    return [
        GraphEdge(
            link_id=r[0],
            thing_a_id=r[1],
            thing_b_id=r[2],
            dominant_relation=r[3],
            is_forward=bool(r[4]),
            state=r[5],
            curation=r[6],
            active_evidence_count=int(r[7]),
            weight=float(r[8]),
        )
        for r in rows
    ]


def active_graph_edges_for_principals(catalogue: Catalogue, allowed: Sequence[str]) -> list[GraphEdge]:
    """Load active edges computed strictly from evidence pieces `allowed` may open and not superseded for `allowed`."""
    allowed_list = sorted({p for p in allowed if p})
    if not allowed_list:
        return []
    rows = catalogue.connection.execute(
        "SELECT tl.id, tl.thing_a_id, tl.thing_b_id, tl.curation, "
        "       le.piece_id, le.relation_kind, le.is_forward, le.confidence "
        "FROM thing_links tl "
        "JOIN link_evidence le ON le.link_id = tl.id "
        "JOIN pieces p ON p.id = le.piece_id "
        "LEFT JOIN content_access ca_old ON ca_old.content_id = p.content_id "
        "LEFT JOIN content_access ca_new ON ca_new.content_id = p.superseded_in "
        "WHERE tl.state = 'active' AND tl.curation <> 'wrong' AND tl.weight > 0.0 "
        "  AND COALESCE(ca_old.allowed_principals, '{}') && %s::text[] "
        "  AND (p.superseded_in IS NULL OR NOT (COALESCE(ca_new.allowed_principals, '{}') && %s::text[])) "
        "ORDER BY tl.id, le.piece_id",
        (allowed_list, allowed_list),
    ).fetchall()
    if not rows:
        return []

    by_link: dict[int, list[tuple[int, str, bool, float]]] = defaultdict(list)
    meta: dict[int, tuple[int, int, str]] = {}
    for lid, a_id, b_id, curation, pid, rel_kind, is_fwd, conf in rows:
        meta[int(lid)] = (int(a_id), int(b_id), str(curation))
        by_link[int(lid)].append((int(pid), str(rel_kind), bool(is_fwd), float(conf)))

    edges: list[GraphEdge] = []
    for lid in sorted(by_link):
        evs = by_link[lid]
        a_id, b_id, curation = meta[lid]
        best = max(evs, key=lambda x: (x[3], x[0]))
        weight = compute_noisy_or_weight([x[3] for x in evs])
        if curation == "confirmed":
            weight = max(weight, 0.95)
        if weight <= 0.0:
            continue
        edges.append(
            GraphEdge(
                link_id=lid,
                thing_a_id=a_id,
                thing_b_id=b_id,
                dominant_relation=best[1],  # type: ignore[arg-type]
                is_forward=best[2],
                state="active",
                curation=curation,  # type: ignore[arg-type]
                active_evidence_count=len(evs),
                weight=weight,
            )
        )
    return edges


def active_edge_principals(catalogue: Catalogue) -> dict[int, frozenset[str]]:
    """Map `link_id -> union of allowed_principals` across active evidence pieces on that link."""
    rows = catalogue.connection.execute(
        f"SELECT le.link_id, ca_old.allowed_principals "
        "FROM link_evidence le "
        "JOIN thing_links tl ON tl.id = le.link_id "
        "JOIN pieces p ON p.id = le.piece_id "
        "LEFT JOIN content_access ca_old ON ca_old.content_id = p.content_id "
        "LEFT JOIN content_access ca_new ON ca_new.content_id = p.superseded_in "
        f"WHERE tl.state = 'active' AND tl.curation <> 'wrong' AND tl.weight > 0.0 AND {_EVIDENCE_ACTIVE}"
    ).fetchall()
    acc: dict[int, set[str]] = defaultdict(set)
    for lid, principals in rows:
        if principals:
            acc[int(lid)].update(principals)
    return {lid: frozenset(ps) for lid, ps in acc.items()}


def extracted_thing_principals(catalogue: Catalogue) -> dict[int, frozenset[str]]:
    """Map `thing_id -> union of allowed_principals` across Stage-2 extracted mentions (excluding raw Stage-1 numbers)."""
    rows = catalogue.connection.execute(
        "SELECT pm.thing_id, ca.allowed_principals "
        "FROM piece_mentions pm "
        "JOIN pieces p ON p.id = pm.piece_id "
        "JOIN content_access ca ON ca.content_id = p.content_id "
        "WHERE pm.source = 'extracted' AND COALESCE(cardinality(ca.allowed_principals), 0) > 0"
    ).fetchall()
    acc: dict[int, set[str]] = defaultdict(set)
    for tid, principals in rows:
        if principals:
            acc[int(tid)].update(principals)
    return {tid: frozenset(ps) for tid, ps in acc.items()}


def place_files_with_principals(
    catalogue: Catalogue,
    content_ids: set[int],
) -> dict[int, list[tuple[int, frozenset[str]]]]:
    """Return `content_id -> [(file_id, place_acl_principals), ...]` for active/compressed files in scanned places."""
    if not content_ids:
        return {}
    rows = catalogue.connection.execute(
        "SELECT f.content_id, f.id, p.acl_principals "
        "FROM files f JOIN places p ON p.id = f.place_id "
        "WHERE p.kind <> 'app' AND f.state IN ('active', 'compressed') AND f.content_id = ANY(%s) "
        "ORDER BY f.id",
        (sorted(content_ids),),
    ).fetchall()
    files: dict[int, list[tuple[int, frozenset[str]]]] = defaultdict(list)
    for cid, fid, acl in rows:
        files[int(cid)].append((int(fid), frozenset(acl or ())))
    return dict(files)


def wrong_pairs(catalogue: Catalogue) -> set[tuple[int, int]]:
    """Return canonical `(thing_a_id, thing_b_id)` pairs marked WRONG so co-mention never resurrects them."""
    return {
        (row[0], row[1])
        for row in catalogue.connection.execute(
            "SELECT thing_a_id, thing_b_id FROM thing_links WHERE curation = 'wrong'"
        )
    }


def thing_ids_for_pieces(catalogue: Catalogue, piece_ids: Sequence[int]) -> dict[int, list[int]]:
    if not piece_ids:
        return {}
    result: dict[int, list[int]] = {int(pid): [] for pid in piece_ids}
    rows = catalogue.connection.execute(
        "SELECT piece_id, thing_id FROM piece_mentions WHERE piece_id = ANY(%s) ORDER BY piece_id, thing_id",
        (list(result.keys()),),
    ).fetchall()
    for pid, tid in rows:
        result[pid].append(tid)
    return result


def pieces_for_things(catalogue: Catalogue, thing_ids: Sequence[int]) -> list[tuple[int, int]]:
    """Return `(piece_id, thing_id)` pairs mentioning any of `thing_ids`."""
    if not thing_ids:
        return []
    return catalogue.connection.execute(
        "SELECT piece_id, thing_id FROM piece_mentions WHERE thing_id = ANY(%s) ORDER BY piece_id, thing_id",
        (sorted({int(tid) for tid in thing_ids}),),
    ).fetchall()


def accessible_pieces_for_things(
    catalogue: Catalogue,
    thing_ids: Sequence[int],
    allowed: Sequence[str],
    *,
    places: Sequence[str] | None = None,
    kinds: Sequence[str] | None = None,
    after: date | None = None,
    before: date | None = None,
    limit: int = 200,
) -> list[tuple[int, int]]:
    """Return `(piece_id, thing_id)` pairs open to `allowed` and matching the search filters."""
    if not thing_ids or not allowed:
        return []
    clauses = ["pm.thing_id = ANY(%s)", "pa.allowed_principals && %s::text[]"]
    params: list[object] = [sorted({int(tid) for tid in thing_ids}), list(allowed)]
    if places is not None:
        clauses.append(
            "EXISTS (SELECT 1 FROM files f JOIN places pl ON pl.id = f.place_id "
            "WHERE f.content_id = p.content_id AND f.state IN ('active', 'compressed') AND pl.name = ANY(%s))"
        )
        params.append(list(places))
    if kinds is not None:
        clauses.append("c.kind = ANY(%s)")
        params.append(list(kinds))
    if after is not None:
        clauses.append("p.source_date >= (%s::date AT TIME ZONE 'UTC')")
        params.append(after)
    if before is not None:
        clauses.append("p.source_date < ((%s::date + 1) AT TIME ZONE 'UTC')")
        params.append(before)
    params.append(limit)
    where_sql = " AND ".join(clauses)
    return catalogue.connection.execute(
        "SELECT pm.piece_id, pm.thing_id "
        "FROM piece_mentions pm "
        "JOIN pieces p ON p.id = pm.piece_id "
        "JOIN contents c ON c.id = p.content_id "
        "JOIN piece_access pa ON pa.piece_id = p.id "
        f"WHERE {where_sql} ORDER BY pm.piece_id DESC, pm.thing_id LIMIT %s",
        params,
    ).fetchall()


def active_content_mentions(catalogue: Catalogue) -> dict[int, set[int]]:
    """Map `content_id -> {thing_id, ...}` for contents that have active or compressed files in scanned places."""
    rows = catalogue.connection.execute(
        "SELECT DISTINCT p.content_id, pm.thing_id "
        "FROM piece_mentions pm "
        "JOIN pieces p ON p.id = pm.piece_id "
        "WHERE EXISTS (SELECT 1 FROM files f JOIN places pl ON pl.id = f.place_id "
        "              WHERE f.content_id = p.content_id AND f.state IN ('active', 'compressed') AND pl.kind <> 'app') "
        "ORDER BY p.content_id, pm.thing_id"
    ).fetchall()
    by_content: dict[int, set[int]] = {}
    for cid, tid in rows:
        by_content.setdefault(cid, set()).add(tid)
    return by_content
