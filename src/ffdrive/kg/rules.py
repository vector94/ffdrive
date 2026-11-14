"""Deterministic anti-hallucination gates and direction canonicalization for extracted relations."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from ffdrive.core.number_lock import (
    ThingKind,
    contains_normalized_alias,
    normalize_alias,
    normalize_text_for_matching,
)
from ffdrive.engines.extractor.interface import RelationCandidate

_SPACE_RE = re.compile(r"\s+")
LOCAL_CONTEXT_CHARS = 120


def _compact_for_grounding(text: str) -> str:
    norm = unicodedata.normalize("NFKC", text).lower()
    return _SPACE_RE.sub(" ", norm).strip()


def canonicalize_inverted_direction(
    rel: RelationCandidate,
    src_kind: ThingKind,
    tgt_kind: ThingKind,
) -> tuple[RelationCandidate, bool]:
    """Auto-flip common small-LLM subject/object inversions on strictly orthogonal predicates."""
    if (
        rel.relation_kind == "owned_by"
        and src_kind == "person"
        and tgt_kind != "person"
    ) or (
        rel.relation_kind == "documented_in"
        and src_kind == "doc_code"
        and tgt_kind != "doc_code"
    ):
        flipped = RelationCandidate(
            source_name=rel.target_name,
            target_name=rel.source_name,
            relation_kind=rel.relation_kind,
            evidence_quote=rel.evidence_quote,
            confidence=rel.confidence,
        )
        return flipped, True
    return rel, False


def validate_relation_candidate(
    candidate: RelationCandidate,
    source_kind: ThingKind,
    target_kind: ThingKind,
    piece_text: str,
    source_aliases: Iterable[str] = (),
    target_aliases: Iterable[str] = (),
) -> tuple[bool, str | None]:
    """Run the 3 deterministic anti-hallucination gates on an extracted relation candidate.

    Returns `(is_valid, reject_reason)`.
    """
    # Gate 1: Reject self-loops (including known alias overlap).
    src_norm = normalize_alias(candidate.source_name)
    tgt_norm = normalize_alias(candidate.target_name)
    src_forms = {src_norm} | {normalize_alias(a) for a in source_aliases if a and a.strip()}
    tgt_forms = {tgt_norm} | {normalize_alias(a) for a in target_aliases if a and a.strip()}
    if src_forms & tgt_forms:
        return False, "self_loop_rejected"

    # Gate 2: Enforce entity-kind signatures (blocks speaker/person-to-hardware co-occurrence noise).
    rel = candidate.relation_kind
    if rel == "owned_by":
        if target_kind != "person" or source_kind == "person":
            return False, "invalid_signature_owned_by_requires_non_person_to_person"
    elif rel == "documented_in":
        if target_kind != "doc_code" or source_kind == "doc_code":
            return False, "invalid_signature_documented_in_requires_to_doc_code"
    elif rel == "has_part":
        if "person" in (source_kind, target_kind) or "doc_code" in (source_kind, target_kind):
            return False, "invalid_signature_has_part_excludes_person_and_doc_code"
    elif rel in ("depends_on", "affects") and "person" in (source_kind, target_kind):
        return False, f"invalid_signature_{rel}_excludes_person"

    # Gate 3: Verbatim quote substring & local-window endpoint check.
    compact_piece = _compact_for_grounding(piece_text)
    compact_quote = _compact_for_grounding(candidate.evidence_quote)
    if not compact_quote:
        return False, "evidence_quote_not_grounded_in_piece"
    match_idx = compact_piece.find(compact_quote)
    if match_idx == -1:
        return False, "evidence_quote_not_grounded_in_piece"

    match_quote = normalize_text_for_matching(candidate.evidence_quote)

    src_in_quote = any(contains_normalized_alias(match_quote, f) for f in src_forms)
    tgt_in_quote = any(contains_normalized_alias(match_quote, f) for f in tgt_forms)
    if not (src_in_quote or tgt_in_quote):
        return False, "neither_endpoint_present_in_evidence_quote"

    if not (src_in_quote and tgt_in_quote):
        win_start = max(0, match_idx - LOCAL_CONTEXT_CHARS)
        while win_start > 0 and not compact_piece[win_start - 1].isspace():
            win_start -= 1
        win_end = min(len(compact_piece), match_idx + len(compact_quote) + LOCAL_CONTEXT_CHARS)
        while win_end < len(compact_piece) and not compact_piece[win_end].isspace():
            win_end += 1
        match_window = normalize_text_for_matching(compact_piece[win_start:win_end])
        src_in_win = any(contains_normalized_alias(match_window, f) for f in src_forms)
        tgt_in_win = any(contains_normalized_alias(match_window, f) for f in tgt_forms)
        if not (src_in_win and tgt_in_win):
            return False, "endpoints_not_both_present_in_local_context"

    return True, None
