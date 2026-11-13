"""Search vectors: the embedders, and the index step that gives pieces their vectors after processing.

EmbeddingGemma 2 runs inside the app with sentence-transformers, on this computer only. It loads once per process and
only when a vector is needed, so the scanner and commands that need no vectors never pay for it. Without it, pieces
are still searchable by their words; the index step then says so, and processing never fails because of it.
"""
from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol

import numpy as np
from huggingface_hub import try_to_load_from_cache

from ffdrive.core.catalogue import Catalogue
from ffdrive.processing.words import words_of

DIMENSIONS = 768
GEMMA = "google/embeddinggemma-2"
MISSING = "the search model is not on this laptop yet: connect to the internet once and run `uv run ffdrive index`"
_DOWNLOADS_ALLOWED = False  # only `ffdrive index` fetches the model: a search never waits on the network


@contextmanager
def downloads_allowed() -> Iterator[None]:
    """Inside, the model may be fetched when it is not on the laptop: for `ffdrive index`, never for a search."""
    global _DOWNLOADS_ALLOWED
    before, _DOWNLOADS_ALLOWED = _DOWNLOADS_ALLOWED, True
    try:
        yield
    finally:
        _DOWNLOADS_ALLOWED = before


def meaning_status(embedder: "Embedder | None") -> tuple[bool, str]:
    """Whether search by meaning works in this process, and what to say about it."""
    if embedder is None:
        return False, "Search by meaning is not set up in this app; it searches by words."
    available = getattr(embedder, "available", None)
    if available is None or available():
        return True, "Search by meaning is on."
    return False, f"Search by meaning is off: {MISSING}."


class EmbedderUnavailable(Exception):
    """The embedding model cannot be loaded or run; search then works by words only."""


class Embedder(Protocol):
    model_name: str

    def embed_texts(self, texts: list[str]) -> np.ndarray:
        """One unit-length float32 row of DIMENSIONS numbers per text, as a document to be found."""

    def embed_images(self, paths: list[Path]) -> np.ndarray:
        """One unit-length float32 row per picture."""

    def embed_query(self, text: str) -> np.ndarray:
        """A unit-length float32 vector for a question or search."""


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
                    if not _DOWNLOADS_ALLOWED:  # a search: answer by words at once, never wait on the network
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


class HashEmbedder:
    """A stand-in for tests: words hashed into DIMENSIONS numbers, so texts sharing words score higher; a picture's
    vector comes from its bytes. Deterministic and instant."""

    model_name = "hash"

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


def _float32(vectors) -> np.ndarray:
    """Rows of float32 numbers of length one. The model normalises in bfloat16, which leaves lengths a few thousandths
    off; normalising again in float32 makes the index's inner product the cosine."""
    rows = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(rows, axis=-1, keepdims=True)
    return rows / np.where(norms == 0, 1, norms)


_DEFAULT: GemmaEmbedder | None = None


def default_embedder() -> Embedder:
    """The process-wide EmbeddingGemma 2, loaded on first use."""
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = GemmaEmbedder()
    return _DEFAULT


def embed_pending(catalogue: Catalogue, embedder: Embedder, data_dir: Path, *, content_id: int | None = None,
                  batch_size: int = 16, progress: Callable[[float], None] | None = None) -> int:
    """Give every piece without vectors (of one content, or all) its text vector and its slide picture's vector,
    and queue each for the index. Returns how many pieces were embedded. Raises EmbedderUnavailable when the model
    cannot run; the pieces embedded until then keep their vectors."""
    from ffdrive.processing.library import slide_picture  # here: library uses the modules that use this one

    conn = catalogue.connection
    rows = conn.execute(
        "SELECT p.id, p.slide_id, p.resolved_text FROM pieces p LEFT JOIN piece_vectors v ON v.piece_id = p.id "
        "WHERE v.piece_id IS NULL AND (%s::bigint IS NULL OR p.content_id = %s) ORDER BY p.id",
        (content_id, content_id)).fetchall()
    done = 0
    for start in range(0, len(rows), batch_size):
        batch = rows[start:start + batch_size]
        texts = embedder.embed_texts([text for _, _, text in batch])
        pictures = {slide_id: slide_picture(catalogue, slide_id, Path(data_dir))
                    for slide_id in {slide_id for _, slide_id, _ in batch if slide_id is not None}}
        drawn = sorted({path for path in pictures.values() if path is not None})
        by_path = dict(zip(drawn, embedder.embed_images(drawn))) if drawn else {}
        written = []
        with catalogue.transaction():
            for (piece_id, slide_id, _), text_vec in zip(batch, texts):
                picture = pictures.get(slide_id) if slide_id is not None else None
                image_vec = by_path.get(picture) if picture is not None else None
                if conn.execute(  # a piece deleted meanwhile, by processing its file again, is skipped
                        "INSERT INTO piece_vectors (piece_id, model, text_vec, image_vec) SELECT %s, %s, %s, %s "
                        "WHERE EXISTS (SELECT 1 FROM pieces WHERE id = %s) ON CONFLICT (piece_id) DO NOTHING",
                        (piece_id, embedder.model_name, text_vec.tolist(),
                         image_vec.tolist() if image_vec is not None else None, piece_id)).rowcount:
                    written.append(piece_id)
            with conn.cursor() as cursor:
                cursor.executemany("INSERT INTO outbox (op, piece_id) VALUES ('upsert_piece', %s)",
                                   [(piece_id,) for piece_id in written])
        done += len(written)
        if progress is not None:
            progress(min(1.0, (start + len(batch)) / len(rows)))
    return done
