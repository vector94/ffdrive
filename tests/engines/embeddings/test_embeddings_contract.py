"""What every search model must do, whichever it is: unit vectors of one width for texts and questions."""
import numpy as np
import pytest

from ffdrive.core.settings import DEFAULT_ENGINES, Settings
from ffdrive.engines import available, load

HEAVY = {"embeddinggemma"}  # loads a model of 1.5 GB: in the slow run only


@pytest.fixture(params=[pytest.param(name, marks=pytest.mark.slow) if name in HEAVY else name
                        for name in available("embeddings")])
def embedder(request):
    return load("embeddings", Settings({**DEFAULT_ENGINES, "embeddings": request.param}, {}))


def test_todays_search_model_is_there():
    assert DEFAULT_ENGINES["embeddings"] in available("embeddings")
    assert "hashing" in available("embeddings")


def test_a_search_model_gives_unit_vectors_of_one_width(embedder):
    assert isinstance(embedder.available(), bool) and isinstance(embedder.model_name, str)
    texts = embedder.embed_texts(["a", "b"])
    query = embedder.embed_query("a")
    assert texts.shape[0] == 2 and texts.dtype == np.float32 and query.shape == (texts.shape[1],)
    assert np.allclose(np.linalg.norm(texts, axis=1), 1.0, atol=1e-3)
    assert np.isclose(np.linalg.norm(query), 1.0, atol=1e-3)
