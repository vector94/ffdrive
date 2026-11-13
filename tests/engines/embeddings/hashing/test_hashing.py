import numpy as np

from ffdrive.engines.embeddings.hashing import HashEmbedder


def test_hash_embedder_gives_unit_vectors_and_close_texts_score_higher():
    embedder = HashEmbedder()
    texts = embedder.embed_texts(["the launch moves to the second quarter", "launch moves to quarter two",
                                  "budget for the pilot team"])
    assert texts.shape == (3, 768) and texts.dtype == np.float32
    assert np.allclose(np.linalg.norm(texts, axis=1), 1.0, atol=1e-5)
    query = embedder.embed_query("when does the launch move")
    assert query @ texts[0] > query @ texts[2]
