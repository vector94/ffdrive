"""Industrial entity normalization, number-skeleton locks, and boundary-safe alias matching.

Prevents sibling-model collisions (such as Radio 4490 vs Radio 4480) during entity resolution
and alias binding, while allowing pure-text codenames (such as Falcon Radio -> Radio 4490)
and guarding short codes against prefix bleed (Chip X9 vs Chip X90).
"""

from __future__ import annotations

import functools
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

ThingKind = Literal["product", "part", "person", "project", "doc_code", "topic"]
RelationKind = Literal["has_part", "depends_on", "affects", "owned_by", "documented_in"]
MentionSource = Literal["extracted", "alias_match", "exact_code"]
LinkState = Literal["active", "replaced", "dormant"]
LinkCuration = Literal["auto", "confirmed", "wrong"]
AuditAction = Literal[
    "mark_wrong", "confirm_link", "reset_link_auto", "merge_things",
    "split_thing", "version_replace", "orphan_prune",
]

THING_KINDS: tuple[ThingKind, ...] = ("product", "part", "person", "project", "doc_code", "topic")
RELATION_KINDS: tuple[RelationKind, ...] = ("has_part", "depends_on", "affects", "owned_by", "documented_in")
MENTION_SOURCES: tuple[MentionSource, ...] = ("extracted", "alias_match", "exact_code")
MENTION_SOURCE_RANK: dict[str, int] = {"alias_match": 1, "exact_code": 2, "extracted": 3}
LINK_STATES: tuple[LinkState, ...] = ("active", "replaced", "dormant")
LINK_CURATIONS: tuple[LinkCuration, ...] = ("auto", "confirmed", "wrong")
AUDIT_ACTIONS: tuple[AuditAction, ...] = (
    "mark_wrong", "confirm_link", "reset_link_auto", "merge_things",
    "split_thing", "version_replace", "orphan_prune",
)


class NumberLockConflictError(ValueError):
    """Raised when an alias binding or entity merge violates numeric skeleton compatibility."""


class AliasCollisionError(ValueError):
    """Raised when a normalized alias is already bound to a different entity."""


@dataclass(frozen=True, slots=True)
class ThingRow:
    id: int
    canonical_name: str
    kind: ThingKind
    number_lock: str | None


@dataclass(frozen=True, slots=True)
class GraphEdge:
    """Active entity-pair edge loaded into memory for Personalized PageRank."""

    link_id: int
    thing_a_id: int
    thing_b_id: int
    dominant_relation: RelationKind
    is_forward: bool
    state: LinkState
    curation: LinkCuration
    active_evidence_count: int
    weight: float


_UNICODE_DASH_RE = re.compile(r"[\u2010-\u2015\u2212]")
_WHITESPACE_RE = re.compile(r"\s+")
_WHITESPACE_SEP_RE = re.compile(r"[\s\-_]+")
_NON_DIGIT_SEP_RE = re.compile(r"(?<!\d)[\-_]+|[\-_]+(?!\d)")
_DIGIT_SEP_RE = re.compile(r"(?<=\d)[\-_]+(?=\d)")
_DIGIT_GAP_RE = re.compile(r"(?<=\d) (?=\d)")
_ESCAPED_DIGIT_HYPHEN_RE = re.compile(r"(?<=\d)\\-(?=\d)")
_CJK_RANGES = r"\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af"
_CJK_CHAR_RE = re.compile(f"^[{_CJK_RANGES}]$")
_NON_CJK_WORD_CLASS = f"[^\\W_{_CJK_RANGES}]"
_ALPHA_DIGIT_GAP_RE = re.compile(
    rf"(?<={_NON_CJK_WORD_CLASS}) (?=\d)|(?<=\d) (?={_NON_CJK_WORD_CLASS})"
)
_ALPHA_DIGIT_ADJ_RE = re.compile(
    rf"(?<=[A-Za-z_\u00c0-\u024f\u0370-\u03ff\u0400-\u04ff])(?=\d)"
    rf"|(?<=\d)(?=[A-Za-z_\u00c0-\u024f\u0370-\u03ff\u0400-\u04ff])"
)
_CJK_GAP_RE = re.compile(rf"(?<=[{_CJK_RANGES}]) | (?=[{_CJK_RANGES}])")
_NUMBER_TOKEN_RE = re.compile(r"\d+(?:\.\d+)*")
_DOC_CODE_PREFIX_RE = re.compile(r"^(doc|spec|dwg|gb|iso|iec|ieee|sop|ecn|bom|pr|tr)[\-_\s\d]", re.IGNORECASE)
_ERICSSON_DOC_RE = re.compile(r"^\d+/\d+\s+\d+-[a-z]{2,5}\s+\d+", re.IGNORECASE)


def _is_non_cjk_alnum(ch: str) -> bool:
    return ch.isalnum() and _CJK_CHAR_RE.match(ch) is None


def normalize_text_for_matching(raw: str) -> str:
    """Normalize prose text for boundary-safe alias scanning while preserving spaces between words and numbers."""
    text = unicodedata.normalize("NFKC", raw).strip().lower()
    if not text:
        return ""
    text = _UNICODE_DASH_RE.sub("-", text)
    text = _DIGIT_SEP_RE.sub("-", text)
    text = _NON_DIGIT_SEP_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text)
    text = _CJK_GAP_RE.sub("", text)
    return text.strip()


def normalize_alias(raw: str) -> str:
    """Normalize an entity name or surface mention into a canonical O(1) lookup key.

    1. NFKC-normalize and lowercase.
    2. Collapse runs of whitespace, hyphens, and underscores into a single space.
    3. Preserve '-' between adjacent digit groups so '12-34' and '123-4' never collide.
    4. Strip spaces at letter-digit boundaries ('R-4490', 'R 4490', 'R4490' -> 'r4490')
       and adjacent to CJK characters.
    """
    text = unicodedata.normalize("NFKC", raw).strip().lower()
    if not text:
        raise ValueError("Alias string cannot be empty or whitespace only.")
    text = _UNICODE_DASH_RE.sub("-", text)
    text = _WHITESPACE_SEP_RE.sub(" ", text).strip()
    if not text:
        raise ValueError("Alias string cannot be empty or whitespace only.")
    text = _DIGIT_GAP_RE.sub("-", text)
    text = _CJK_GAP_RE.sub("", text)
    text = _ALPHA_DIGIT_GAP_RE.sub("", text).strip()
    if not text:
        raise ValueError("Alias string cannot be empty or whitespace only.")
    return text


def extract_number_lock(raw: str) -> str | None:
    """Extract the numeric skeleton of an industrial identifier, keeping leading zeros and dots.

    Examples:
      'Radio 4490'      -> '4490'
      'Chip X-9'        -> '9'
      'DOC-2024-01'     -> '2024-01'
      'Radio 4490 v2.1' -> '4490-2.1'
      'Thermal issue'   -> None
    """
    norm = unicodedata.normalize("NFKC", raw)
    tokens = _NUMBER_TOKEN_RE.findall(norm)
    return "-".join(tokens) if tokens else None


def are_number_locks_compatible(lock_a: str | None, lock_b: str | None) -> bool:
    """Return True unless both sides carry numeric skeletons that differ."""
    if lock_a is None or lock_b is None:
        return True
    return lock_a == lock_b


def assert_number_locks_compatible(
    lock_a: str | None,
    lock_b: str | None,
    label_a: str = "source",
    label_b: str = "target",
) -> None:
    if not are_number_locks_compatible(lock_a, lock_b):
        raise NumberLockConflictError(
            f"Number lock conflict between {label_a} ({lock_a!r}) and {label_b} ({lock_b!r})."
        )


@functools.lru_cache(maxsize=8192)
def build_alias_boundary_pattern(alias_norm: str) -> re.Pattern[str]:
    """Build a boundary-guarded regex so 'chip x9' matches 'chip x-9' cleanly but never 'chip x90' or 'chip x9-1'."""
    parts = [
        _ESCAPED_DIGIT_HYPHEN_RE.sub(r"[ \-]", re.escape(chunk))
        for chunk in _ALPHA_DIGIT_ADJ_RE.split(alias_norm)
    ]
    body = " ?".join(parts)
    left_guard = rf"(?<!{_NON_CJK_WORD_CLASS})(?<!\d[\-\.])" if _is_non_cjk_alnum(alias_norm[0]) else ""
    right_guard = rf"(?!{_NON_CJK_WORD_CLASS})(?![\-\.]\d)" if _is_non_cjk_alnum(alias_norm[-1]) else ""
    return re.compile(f"{left_guard}{body}{right_guard}")


def _collapse_for_precheck(match_text: str) -> str:
    return _DIGIT_GAP_RE.sub("-", _ALPHA_DIGIT_GAP_RE.sub("", match_text))


def contains_normalized_alias(match_text: str, alias_norm: str, *, collapsed_text: str | None = None) -> bool:
    """Check whether `alias_norm` appears in `match_text` with alphanumeric/numeric boundaries intact."""
    if not alias_norm or not match_text:
        return False
    haystack = collapsed_text if collapsed_text is not None else _collapse_for_precheck(match_text)
    if alias_norm not in haystack:
        return False
    return build_alias_boundary_pattern(alias_norm).search(match_text) is not None


def infer_kind_for_exact_code(code: str) -> ThingKind:
    """Infer the default ThingKind for a deterministic code not yet classified by an extractor."""
    cleaned = code.strip()
    if _DOC_CODE_PREFIX_RE.match(cleaned) or _ERICSSON_DOC_RE.match(cleaned):
        return "doc_code"
    return "part"


def find_alias_matches_in_text(
    text: str,
    alias_map: Mapping[str, int],
    min_alias_len: int = 2,
) -> set[int]:
    """Scan `text` against `{alias_norm: thing_id}` with boundary protection and return matched thing IDs."""
    match_text = normalize_text_for_matching(text)
    if not match_text or not alias_map:
        return set()
    collapsed_text = _collapse_for_precheck(match_text)
    return {
        thing_id
        for alias_norm, thing_id in alias_map.items()
        if len(alias_norm) >= min_alias_len
        and contains_normalized_alias(match_text, alias_norm, collapsed_text=collapsed_text)
    }
