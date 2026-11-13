"""A search model with no model, for tests and quick tries: words hashed into numbers, so texts sharing words score
higher, and a picture's vector from its bytes. Deterministic and instant."""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np

from ffdrive.core.words import words_of
from ffdrive.engines.embeddings.interface import DIMENSIONS, Embedder


def create(options: dict) -> Embedder:
    """It takes no options."""
    return HashEmbedder()


class HashEmbedder:
    """Words hashed into DIMENSIONS numbers; a picture's vector from its bytes."""

    model_name = "hash"

    def available(self) -> bool:
        return True

    def embed_texts(self, texts: list[str]) -> np.ndarray:
        return np.vstack([self._words(text) for text in texts]) if texts else np.zeros((0, DIMENSIONS), np.float32)

    def embed_images(self, paths: list[Path]) -> np.ndarray:
        if not paths:
            return np.zeros((0, DIMENSIONS), np.float32)
        return np.vstack([self._bytes(Path(path).read_bytes()) for path in paths])

    def embed_query(self, text: str) -> np.ndarray:
        return self._words(text)

    @staticmethod
    def _words(text: str) -> np.ndarray:
        vector = np.zeros(DIMENSIONS, np.float32)
        for word in words_of(text):
            vector[int.from_bytes(hashlib.blake2b(word.encode(), digest_size=8).digest(), "big") % DIMENSIONS] += 1
        return _unit(vector)

    @staticmethod
    def _bytes(data: bytes) -> np.ndarray:
        seed = int.from_bytes(hashlib.sha256(data).digest()[:8], "big")
        return _unit(np.random.default_rng(seed).standard_normal(DIMENSIONS).astype(np.float32))


def _unit(vector: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vector))
    if norm == 0.0:
        vector = np.zeros(DIMENSIONS, np.float32)
        vector[0] = 1.0
        return vector
    return (vector / norm).astype(np.float32)
