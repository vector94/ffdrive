"""Unit tests for the 3-gate anti-hallucination validator, pure-NumPy PPR engine, and JSON parser."""

import pytest

from ffdrive.core.number_lock import GraphEdge
from ffdrive.engines.extractor.interface import RelationCandidate
from ffdrive.engines.extractor.ollama import EXTRACTION_JSON_SCHEMA, parse_extraction_payload
from ffdrive.kg.ppr import PprEngine, format_reasoning_path
from ffdrive.kg.rules import canonicalize_inverted_direction, validate_relation_candidate
from ffdrive.kg.store import compute_noisy_or_weight


def test_canonicalize_inverted_direction_flips_orthogonal_predicates():
    inv_owner = RelationCandidate(
        source_name="Alice",
        target_name="Project Aurora",
        relation_kind="owned_by",
        evidence_quote="Alice leads Project Aurora.",
    )
    flipped, changed = canonicalize_inverted_direction(inv_owner, "person", "project")
    assert changed is True
    assert (flipped.source_name, flipped.target_name) == ("Project Aurora", "Alice")

    inv_doc = RelationCandidate(
        source_name="DOC-2024-01",
        target_name="PA-20",
        relation_kind="documented_in",
        evidence_quote="DOC-2024-01 specifies the PA-20 thermal envelope.",
    )
    flipped_doc, changed_doc = canonicalize_inverted_direction(inv_doc, "doc_code", "part")
    assert changed_doc is True
    assert (flipped_doc.source_name, flipped_doc.target_name) == ("PA-20", "DOC-2024-01")

    already_valid, changed_valid = canonicalize_inverted_direction(flipped, "project", "person")
    assert changed_valid is False and already_valid == flipped


def test_validate_relation_candidate_enforces_all_three_gates_and_word_safe_window():
    piece = (
        "Meeting notes: Alice opened the review. "
        + ("Filler sentence about schedule and logistics. " * 6)
        + "Radio 4490 integrates RF power amplifier PA-20, which suffers from PA thermal throttling above 55C."
    )

    # Gate 1: self-loop via alias normalization and known alias overlap.
    ok, reason = validate_relation_candidate(
        RelationCandidate("Radio 4490", "Radio-4490", "has_part", "Radio 4490 integrates RF power amplifier PA-20"),
        "product",
        "product",
        piece,
    )
    assert (ok, reason) == (False, "self_loop_rejected")
    ok, reason = validate_relation_candidate(
        RelationCandidate("Radio 4490", "R-4490", "has_part", "Radio 4490 integrates RF power amplifier PA-20"),
        "product",
        "product",
        piece,
        source_aliases=["R-4490"],
    )
    assert (ok, reason) == (False, "self_loop_rejected")

    # Gate 2: person linked with hardware predicate.
    ok, reason = validate_relation_candidate(
        RelationCandidate("Alice", "PA-20", "affects", "Alice opened the review."),
        "person",
        "part",
        piece,
    )
    assert (ok, reason) == (False, "invalid_signature_affects_excludes_person")

    # Gate 3a: fabricated quote not verbatim in piece.
    ok, reason = validate_relation_candidate(
        RelationCandidate("Radio 4490", "PA-20", "has_part", "Radio 4490 contains PA-20 inside."),
        "product",
        "part",
        piece,
    )
    assert (ok, reason) == (False, "evidence_quote_not_grounded_in_piece")

    # Gate 3b: distant co-occurrence across >120 chars rejected even when quote is real.
    ok, reason = validate_relation_candidate(
        RelationCandidate("PA-20", "Alice", "owned_by", "Alice opened the review."),
        "part",
        "person",
        piece,
    )
    assert (ok, reason) == (False, "endpoints_not_both_present_in_local_context")

    # Gate 3c: window snapping never slices "Chip X90" mid-token into a false match for "Chip X9".
    boundary_piece = "Board uses Chip X90 " + ("x" * 114) + "Quote anchor mentions PA-20."
    ok, reason = validate_relation_candidate(
        RelationCandidate("Chip X9", "PA-20", "depends_on", "Quote anchor mentions PA-20."),
        "part",
        "part",
        boundary_piece,
    )
    assert ok is False

    # Valid verbatim relation passes all 3 gates.
    ok, reason = validate_relation_candidate(
        RelationCandidate(
            "Radio 4490",
            "PA-20",
            "has_part",
            "Radio 4490 integrates RF power amplifier PA-20",
        ),
        "product",
        "part",
        piece,
    )
    assert (ok, reason) == (True, None)

    # Valid local-clause subject ellipsis within 120 chars passes Gate 3.
    ok, reason = validate_relation_candidate(
        RelationCandidate(
            "PA thermal throttling",
            "PA-20",
            "affects",
            "which suffers from PA thermal throttling above 55C",
        ),
        "topic",
        "part",
        piece,
    )
    assert (ok, reason) == (True, None)


def test_pure_numpy_ppr_and_bounded_hops_trace_multihop_reverse_chains():
    edges = [
        GraphEdge(
            link_id=10,
            thing_a_id=1,
            thing_b_id=2,
            dominant_relation="has_part",
            is_forward=True,
            state="active",
            curation="auto",
            active_evidence_count=2,
            weight=0.9,
        ),
        GraphEdge(
            link_id=11,
            thing_a_id=2,
            thing_b_id=3,
            dominant_relation="affects",
            is_forward=False,  # 3 (PA thermal throttling) -> 2 (PA-20)
            state="active",
            curation="auto",
            active_evidence_count=1,
            weight=0.85,
        ),
    ]

    engine = PprEngine(alpha=0.85, reverse_damping=0.65)
    results = engine.run(edges, seed_weights={1: 1.0}, min_score=0.0)
    assert sum(node.ppr_score for node in results.values()) == pytest.approx(1.0, abs=1e-5)
    assert results[1].hop_distance == 0
    assert results[2].hop_distance == 1
    assert results[3].hop_distance == 2

    names = {1: "Radio 4490", 2: "PA-20", 3: "PA thermal throttling"}
    assert format_reasoning_path(results[1], names) == "direct match: Radio 4490"
    assert format_reasoning_path(results[3], names) == (
        "Radio 4490 --[has_part]--> PA-20 <--[affects]-- PA thermal throttling"
    )

    bounded = engine.trace_bounded_hops(edges, seeds={1}, max_hops=2)
    assert format_reasoning_path(bounded[3], names) == (
        "Radio 4490 --[has_part]--> PA-20 <--[affects]-- PA thermal throttling"
    )

    strict_directed = PprEngine(alpha=0.85, reverse_damping=0.0).run(edges, seed_weights={1: 1.0}, min_score=0.0)
    assert 3 not in strict_directed
    assert sum(node.ppr_score for node in strict_directed.values()) == pytest.approx(1.0, abs=1e-5)


def test_ollama_schema_is_ref_free_and_parser_isolates_malformed_items_and_truncated_json():
    schema_str = str(EXTRACTION_JSON_SCHEMA)
    assert "$ref" not in schema_str and "$defs" not in schema_str

    # Truncated JSON from LLM output cap must degrade cleanly instead of poisoning the retry queue.
    truncated = parse_extraction_payload('{"entities": [{"name": "Radio 4490"')
    assert truncated.entities == [] and truncated.relations == [] and truncated.dropped_entities == 1

    payload = {
        "entities": [
            {"name": "Radio 4490", "kind": "product", "aliases": ["Falcon Radio", ""]},
            {"name": "", "kind": "product", "aliases": []},  # invalid blank name
            {"name": "BadKind", "kind": "galaxy", "aliases": []},  # invalid enum
        ],
        "relations": [
            {
                "source_name": "Radio 4490",
                "target_name": "PA-20",
                "relation_kind": "has_part",
                "evidence_quote": "Radio 4490 uses PA-20.",
                "confidence": 0.9,
            },
            {
                "source_name": "Radio 4490",
                "target_name": "PA-20",
                "relation_kind": "has_part",
                "evidence_quote": "ok",  # quote too short (<4 chars)
                "confidence": 0.9,
            },
            {
                "source_name": "Radio 4490",
                "target_name": "PA-20",
                "relation_kind": "has_part",
                "evidence_quote": "Radio 4490 uses PA-20.",
                "confidence": True,  # bool is not a valid float confidence
            },
        ],
    }
    res = parse_extraction_payload(payload)
    assert len(res.entities) == 1 and res.dropped_entities == 2
    assert res.entities[0].name == "Radio 4490" and res.entities[0].aliases == ("Falcon Radio",)
    assert len(res.relations) == 1 and res.dropped_relations == 2
    assert res.relations[0].confidence == 0.9


def test_noisy_or_weight_aggregates_independent_evidence():
    assert compute_noisy_or_weight([]) == 0.0
    assert compute_noisy_or_weight([0.8]) == 0.8
    assert compute_noisy_or_weight([0.8, 0.8]) == 0.96
