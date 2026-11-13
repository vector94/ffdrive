"""Search vectors: the index step after processing, `ffdrive index`, and what health says of them."""
import time

from fastapi.testclient import TestClient

from decks import make_deck, make_pptx
from fakes import speaking, use_engines
from signing_in import signed_in
from ffdrive.engines.embeddings import embeddinggemma as gemma
from ffdrive.cli import main
from ffdrive.engines.embeddings.embeddinggemma import GemmaEmbedder
from ffdrive.engines.embeddings.hashing import HashEmbedder
from ffdrive.engines.embeddings.interface import EmbedderUnavailable
from ffdrive.search.vectors import embed_pending
from ffdrive.processing.pdfs import add_pdf
from ffdrive.web.app import create_app

LOCAL = "http://127.0.0.1"
WORDS_ONLY = "searchable by words until the search model is installed"


def doc(cat, path):
    return cat.get_slide(add_pdf(cat, path)[0]).origin_source_id


def waiting(cat):
    return cat.connection.execute("SELECT count(*) FROM outbox WHERE processed_at IS NULL").fetchone()[0]


class Unavailable(HashEmbedder):
    """An embedder whose model is not on the laptop."""

    def embed_texts(self, texts):
        raise EmbedderUnavailable("the search model is not on this laptop yet")

    embed_images = embed_query = embed_texts


def finished_jobs(client, timeout=120):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        jobs = client.get("/api/jobs").json()
        if jobs and all(j["status"] in ("done", "failed") for j in jobs):
            return jobs
        time.sleep(0.2)
    raise AssertionError("processing did not finish")


def app_with(embedder, tmp_path):
    return signed_in(TestClient(create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                                           engines=speaking(embeddings=embedder)), base_url=LOCAL))


def test_embed_pending_writes_vectors_once_and_queues_the_pieces(cat, tmp_path):
    doc(cat, make_deck(tmp_path / "Radio.pdf", ["Radio 4490", "Power budget"]))
    cat.connection.execute("UPDATE outbox SET processed_at = now()")
    assert embed_pending(cat, HashEmbedder(), tmp_path / "data") == 2
    rows = cat.connection.execute("SELECT model, array_length(text_vec, 1), array_length(image_vec, 1) "
                                  "FROM piece_vectors ORDER BY piece_id").fetchall()
    assert rows == [("hash", 768, 768), ("hash", 768, 768)]  # a PDF page's picture is drawn for it
    assert waiting(cat) == 2
    assert embed_pending(cat, HashEmbedder(), tmp_path / "data") == 0


def test_a_deck_job_ends_with_an_index_step(db, cat, tmp_path, no_libreoffice):
    deck = make_pptx(tmp_path / "Review.pptx", [("Radio 4490", ["Chip X9"], ""), ("Thermal", ["Fan 40%"], "")])
    with app_with(HashEmbedder(), tmp_path) as client:
        client.post("/api/add", json={"path": str(deck)})
        [job] = finished_jobs(client)
    assert (job["status"], job["step"], job["message"]) == ("done", "index", "2 slides")
    assert cat.connection.execute("SELECT count(*) FROM piece_vectors").fetchone()[0] == 2


def test_without_the_model_a_job_still_finishes_and_says_words_only(db, cat, tmp_path):
    pdf = make_deck(tmp_path / "Radio.pdf", ["Radio 4490", "Power budget"])
    with app_with(Unavailable(), tmp_path) as client:
        client.post("/api/add", json={"path": str(pdf)})
        [job] = finished_jobs(client)
    assert job["status"] == "done" and job["message"].endswith(f"; {WORDS_ONLY}")
    assert cat.connection.execute("SELECT count(*) FROM piece_vectors").fetchone()[0] == 0
    assert waiting(cat) == 2  # the pieces still go to the index, to be found by their words


def test_ffdrive_index_gives_pieces_to_older_contents_and_embeds_them(cat, tmp_path, monkeypatch, capsys):
    content = doc(cat, make_deck(tmp_path / "Radio.pdf", ["Radio 4490", "Power budget", "Cooling"]))
    cat.connection.execute("DELETE FROM pieces")  # processed before pieces existed
    use_engines(monkeypatch, embeddings=HashEmbedder)
    assert main(["--data", str(tmp_path / "data"), "index"]) == 0
    assert len(cat.pieces_of(content)) == 3
    assert cat.connection.execute("SELECT count(*) FROM piece_vectors").fetchone()[0] == 3
    out = capsys.readouterr().out
    assert "1 file given its pieces" in out and "3 pieces embedded" in out


def test_health_says_how_to_get_the_search_model_when_it_is_missing(db, tmp_path, monkeypatch):
    monkeypatch.setattr(gemma, "try_to_load_from_cache", lambda *args, **kwargs: None)  # not on this laptop
    with app_with(GemmaEmbedder(), tmp_path) as client:
        health = client.get("/api/health").json()
    assert health["meaning"] == "off" and "uv run ffdrive index" in health["meaning_message"]


def test_health_says_search_by_meaning_is_on_when_the_model_is_there(db, tmp_path):
    with app_with(HashEmbedder(), tmp_path) as client:
        assert client.get("/api/health").json()["meaning"] == "ok"


class Broken(HashEmbedder):
    """An embedder that fails in a way nobody planned for."""

    def embed_texts(self, texts):
        raise RuntimeError("out of memory")


def test_an_index_step_that_breaks_never_fails_a_processed_file(db, cat, tmp_path):
    pdf = make_deck(tmp_path / "Radio.pdf", ["Radio 4490", "Power budget"])
    with app_with(Broken(), tmp_path) as client:
        client.post("/api/add", json={"path": str(pdf)})
        [job] = finished_jobs(client)
    assert job["status"] == "done" and "search vectors could not be made" in job["message"]
    assert "out of memory" in job["message"]


def test_a_piece_deleted_while_embedding_is_skipped(cat, tmp_path):
    pieces = cat.pieces_of(doc(cat, make_deck(tmp_path / "Radio.pdf", ["Radio 4490", "Power budget", "Cooling"])))

    class Deleting(HashEmbedder):  # the file is processed again meanwhile, and its old pieces go
        def embed_texts(self, texts):
            cat.connection.execute("DELETE FROM pieces WHERE id = %s", (pieces[0].id,))
            return super().embed_texts(texts)

    assert embed_pending(cat, Deleting(), tmp_path / "data") == 2
    assert cat.connection.execute("SELECT count(*) FROM piece_vectors").fetchone()[0] == 2
