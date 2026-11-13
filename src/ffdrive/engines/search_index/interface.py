"""The search index: what every search index engine does.

It holds a copy of the pieces for searching, which Postgres can always rebuild. Shared, whichever engine runs: what a
piece's document holds (search/documents.py), the outbox that keeps the index in step and its worker, the check
against Postgres that the person may open each hit, versions, and the shape of hits and answers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Protocol


class SearchUnavailable(Exception):
    """The search index does not answer; the message says how to start it."""


@dataclass(frozen=True)
class SearchFilters:
    places: list[str] | None = None
    kinds: list[str] | None = None  # recording, pdf, pptx, document or image
    after: date | None = None
    before: date | None = None
    include_older_versions: bool = False


@dataclass(frozen=True)
class QueryVectors:
    text: list[float] | None = None  # the question's vector, against the pieces' text vectors
    image: list[float] | None = None  # against their slide pictures' vectors


class SearchIndex(Protocol):
    def status(self) -> tuple[bool, str]:
        """Whether it answers, and what to say about it: how to start it when it does not."""

    def ensure(self) -> None:
        """Make the index, and whatever it ranks with, when missing. Raises SearchUnavailable."""

    def write(self, documents: dict[int, dict | None]) -> dict[int, str]:
        """Index each piece's document, by piece id; None removes the piece. Gives the pieces it refused, with why.
        Raises SearchUnavailable."""

    def refresh(self) -> None:
        """Make what was written searchable at once. Raises SearchUnavailable."""

    def query(self, text: str, vectors: QueryVectors | None, allowed: list[str], filters: SearchFilters, limit: int,
              *, codes: list[str] = ()) -> list[tuple[int, float]]:
        """Piece ids with scores, best first: by `text` and the exact `codes` in it, and by `vectors` when given; only
        pieces open to one of `allowed`, within `filters`. Raises SearchUnavailable."""

    def drop(self) -> None:
        """Delete the index and everything it ranks with, to build them again. Raises SearchUnavailable."""
