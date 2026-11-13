"""Today's search model: EmbeddingGemma 2, run inside ffdrive with sentence-transformers, on this laptop only.

It loads once per process and only when a vector is needed, so the scanner and commands that need no vectors never pay
for it. Without it, pieces are still searchable by their words.
"""

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np
from huggingface_hub import try_to_load_from_cache

from ffdrive.engines.embeddings.interface import DIMENSIONS, MISSING, Embedder, EmbedderUnavailable, may_download

GEMMA = "google/embeddinggemma-2"


def create(options: dict) -> Embedder:
    """Option `model`: the model, by its name on Hugging Face (default: EmbeddingGemma 2)."""
    return GemmaEmbedder(options.get("model", GEMMA))


def _sentence_transformer():
    from sentence_transformers import SentenceTransformer  # heavy: imported only when the model is needed

    return SentenceTransformer


class GemmaEmbedder:
    """EmbeddingGemma 2 through sentence-transformers. Loads on first use, from this laptop first: going online
    only when the weights are missing means a firewalled network never stalls it."""

    def __init__(self, model: str = GEMMA):
        self.model = model
        self.model_name = model.rsplit("/", 1)[-1]
        self._loaded = None
        self._lock = threading.Lock()

    def load(self):
        with self._lock:
            if self._loaded is None:
                cls = _sentence_transformer()
                # bfloat16, never float16, which overflows to NaN; no audio tower: pieces are text and pictures
                options = {"model_kwargs": {"dtype": "bfloat16"}, "config_kwargs": {"audio_config": None}}
                try:
                    self._loaded = cls(self.model, local_files_only=True, **options)
                except OSError as missing:
                    if not may_download():  # a search: answer by words at once, never wait on the network
                        raise EmbedderUnavailable(MISSING) from missing
                    try:
                        self._loaded = cls(self.model, local_files_only=False, **options)
                    except Exception as error:  # no network, a gated download, a broken cache
                        raise EmbedderUnavailable(MISSING) from error
            return self._loaded

    def available(self) -> bool:
        """Loaded, or its weights are on this laptop: a file check, with no network and no loading."""
        if self._loaded is not None:
            return True
        return isinstance(try_to_load_from_cache(self.model, "model.safetensors"), str)

    def embed_texts(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, DIMENSIONS), np.float32)
        return _float32(self.load().encode_document(texts, normalize_embeddings=True, convert_to_numpy=True))

    def embed_images(self, paths: list[Path]) -> np.ndarray:
        from PIL import Image

        if not paths:
            return np.zeros((0, DIMENSIONS), np.float32)
        pictures = []
        for path in paths:
            with Image.open(path) as picture:
                pictures.append(picture.convert("RGB"))
        return _float32(self.load().encode(pictures, normalize_embeddings=True, convert_to_numpy=True))

    def embed_query(self, text: str) -> np.ndarray:
        return _float32(self.load().encode_query([text], normalize_embeddings=True, convert_to_numpy=True))[0]


def _float32(vectors) -> np.ndarray:
    """Rows of float32 numbers of length one. The model normalises in bfloat16, which leaves lengths a few thousandths
    off; normalising again in float32 makes the index's inner product the cosine."""
    rows = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(rows, axis=-1, keepdims=True)
    return rows / np.where(norms == 0, 1, norms)
