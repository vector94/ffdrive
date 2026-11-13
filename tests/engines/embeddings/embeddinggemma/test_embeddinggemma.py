"""Today's search model, EmbeddingGemma 2: looked for on the laptop first, never downloaded by a search."""
import numpy as np
import pytest

from ffdrive.engines.embeddings import embeddinggemma as gemma
from ffdrive.engines.embeddings import interface
from ffdrive.engines.embeddings.embeddinggemma import GemmaEmbedder
from ffdrive.engines.embeddings.interface import EmbedderUnavailable


def test_the_model_is_looked_for_on_the_laptop_before_the_internet(monkeypatch):
    calls = []

    class FakeSentenceTransformer:
        def __init__(self, name, *, local_files_only, **kwargs):
            calls.append(local_files_only)
            if local_files_only:
                raise OSError("not in the cache")
            self.prompts = {}

    monkeypatch.setattr(gemma, "_sentence_transformer", lambda: FakeSentenceTransformer)
    monkeypatch.setattr(interface, "_DOWNLOADS_ALLOWED", True)  # as `ffdrive index` allows
    GemmaEmbedder().load()
    assert calls == [True, False]


def test_a_search_never_downloads_the_model(monkeypatch):
    calls = []

    class FakeSentenceTransformer:
        def __init__(self, name, *, local_files_only, **kwargs):
            calls.append(local_files_only)
            raise OSError("not in the cache")

    monkeypatch.setattr(gemma, "_sentence_transformer", lambda: FakeSentenceTransformer)
    with pytest.raises(EmbedderUnavailable, match="ffdrive index"):
        GemmaEmbedder().load()
    assert calls == [True]  # never online: a search must not wait on the network or start a 1.5 GB download


def test_a_model_that_cannot_be_fetched_is_unavailable(monkeypatch):
    class NowhereSentenceTransformer:
        def __init__(self, name, **kwargs):
            raise OSError("no network")

    monkeypatch.setattr(gemma, "_sentence_transformer", lambda: NowhereSentenceTransformer)
    with pytest.raises(EmbedderUnavailable, match="ffdrive index"):
        GemmaEmbedder().load()


@pytest.mark.slow
def test_gemma_embedder_gives_768_finite_unit_numbers_for_text_and_a_picture(tmp_path):
    from PIL import Image

    picture = tmp_path / "slide.png"
    Image.new("RGB", (320, 180), "white").save(picture)
    embedder = GemmaEmbedder()
    vectors = np.vstack([embedder.embed_texts(["Radio 4490 uses chip X9"]), embedder.embed_images([picture]),
                         embedder.embed_query("which chip does radio 4490 use")[None, :]])
    assert vectors.shape == (3, 768) and vectors.dtype == np.float32 and np.isfinite(vectors).all()
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0, atol=1e-3)
