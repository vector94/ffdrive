"""Search vectors: what every search model (embeddings engine) does.

A search model turns texts, pictures and questions into vectors of DIMENSIONS numbers, so that search finds pieces by
what they mean as well as by their words. Shared, whichever engine runs: giving pieces their vectors after processing,
and searching with them (search/vectors.py, search/search.py).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol

import numpy as np

DIMENSIONS = 768  # every engine's vectors have this many numbers: the search index is made for them
MISSING = "the search model is not on this laptop yet: connect to the internet once and run `uv run ffdrive index`"
_DOWNLOADS_ALLOWED = False  # only `ffdrive index` fetches a model: a search never waits on the network


@contextmanager
def downloads_allowed() -> Iterator[None]:
    """Inside, a model may be fetched when it is not on the laptop: for `ffdrive index`, never for a search."""
    global _DOWNLOADS_ALLOWED
    before, _DOWNLOADS_ALLOWED = _DOWNLOADS_ALLOWED, True
    try:
        yield
    finally:
        _DOWNLOADS_ALLOWED = before


def may_download() -> bool:
    """Whether a model missing from the laptop may be fetched now (see downloads_allowed)."""
    return _DOWNLOADS_ALLOWED


class EmbedderUnavailable(Exception):
    """The search model cannot be loaded or run; search then works by words only."""


class Embedder(Protocol):
    model_name: str  # kept with each vector

    def available(self) -> bool:
        """Whether it can run, found without the network and without loading it: such as its weights being here."""

    def embed_texts(self, texts: list[str]) -> np.ndarray:
        """One unit-length float32 row of DIMENSIONS numbers per text, as a document to be found."""

    def embed_images(self, paths: list[Path]) -> np.ndarray:
        """One unit-length float32 row per picture."""

    def embed_query(self, text: str) -> np.ndarray:
        """A unit-length float32 vector for a question or search."""
