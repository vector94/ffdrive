"""Structured entity and relation extraction from a passage: what every extractor engine provides."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from ffdrive.core.number_lock import RelationKind, ThingKind


class ExtractorUnavailable(Exception):
    """The extractor model cannot run right now; the message says how to start or pull it."""


@dataclass(frozen=True, slots=True)
class EntityCandidate:
    name: str
    kind: ThingKind
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RelationCandidate:
    source_name: str
    target_name: str
    relation_kind: RelationKind
    evidence_quote: str
    confidence: float = 0.8


@dataclass(slots=True)
class ExtractionResult:
    entities: list[EntityCandidate] = field(default_factory=list)
    relations: list[RelationCandidate] = field(default_factory=list)
    dropped_entities: int = 0
    dropped_relations: int = 0


class Extractor(Protocol):
    model: str

    def status(self) -> tuple[bool, str]:
        """Whether the extractor is reachable and installed, and a plain-English status message."""

    def extract(self, text: str, exact_codes: Sequence[str] = ()) -> ExtractionResult:
        """Extract typed entities and grounded relations from `text`."""
