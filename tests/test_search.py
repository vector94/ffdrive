"""Search: words, meaning and pictures, permissions inside every list, versions, and the final check."""
from fastapi.testclient import TestClient

from conftest import NOWHERE, place_with
from decks import REV_A, REV_B, REV_C, make_deck
from ffdrive import embed
from ffdrive.cli import main
from ffdrive.embed import EmbedderUnavailable, HashEmbedder, embed_pending
from ffdrive.inventory import Inventory
from ffdrive.library import time_param
from ffdrive.opensearch_index import IndexTarget
from ffdrive.outbox import drain_outbox
from ffdrive.pdfs import add_pdf
from ffdrive.scan import scan_place
from ffdrive.search import SearchFilters, search_pieces
from ffdrive.web.app import create_app

GUEST, HR = frozenset({"guest"}), frozenset({"hr"})
PLAN = ["Plan overview", "Budget for quarter one", "Budget for quarter two", "Launch dates", "Risks"]


class Unavailable(HashEmbedder):
    def embed_query(self, text):
        raise EmbedderUnavailable("the search model is not on this laptop yet")


def doc(cat, path):
    return cat.get_slide(add_pdf(cat, path)[0]).origin_source_id


def ready(cat, target, tmp_path):
    embed_pending(cat, HashEmbedder(), tmp_path / "data")
    drain_outbox(cat, target)


def search(cat, target, query, principals=GUEST, **options):
    return search_pieces(cat, target, HashEmbedder(), query, principals=principals, **options)


def where(result):
    return [(hit.content_id, hit.page_number) for hit in result.hits]


def scanned(cat, tmp_path, place, *pdfs, principals=None):
    scan_place(cat, place_with(tmp_path / place, *pdfs), name=place)
    if principals is not None:
        Inventory(cat).set_place_access(place, principals)


def test_time_param_rounds_like_the_viewer():
    assert [time_param(s) for s in (14.0, 14.4, 14.41, 123456.7)] == ["14", "14.4", "14.5", "123456.7"]


def test_a_user_allowed_few_files_still_gets_all_of_them(cat, tmp_path, os_target):
    words = [f"{a}{b}" for a in "bcdfghjklm" for b in ("ax", "ey", "iz", "ob", "uc", "yd")]  # 60 different words
    handbook = make_deck(tmp_path / "HR handbook.pdf", [f"Launch plan for {w}" for w in words])
    notes = make_deck(tmp_path / "Team notes.pdf", ["Launch plan for the team", "Launch plan dates", "Launch plan risks"])
    scanned(cat, tmp_path, "hr", handbook, principals=["hr"])
    scanned(cat, tmp_path, "open", notes)
    doc(cat, handbook)
    team = doc(cat, notes)
    ready(cat, os_target, tmp_path)
    assert sorted(where(search(cat, os_target, "launch plan"))) == [(team, 1), (team, 2), (team, 3)]


def test_a_permission_taken_away_a_moment_ago_never_leaves_the_server(cat, tmp_path, os_target):
    pdf = make_deck(tmp_path / "Pay scales.pdf", ["Pay scales 2026", "Bonus rules"])
    scanned(cat, tmp_path, "open", pdf)
    scanned(cat, tmp_path, "hr", pdf, principals=["hr"])
    content = doc(cat, pdf)
    ready(cat, os_target, tmp_path)
    Inventory(cat).forget_place("open")  # not applied to the index yet: it still says everyone
    assert search(cat, os_target, "pay scales").hits == []
    assert {hit.content_id for hit in search(cat, os_target, "pay scales", principals=HR).hits} == {content}


def test_words_only_search_returns_only_matching_pieces(cat, tmp_path, os_target):
    content = doc(cat, make_deck(tmp_path / "Plan.pdf", PLAN))
    drain_outbox(cat, os_target)  # no vectors: words only
    result = search_pieces(cat, os_target, None, "budget", principals=GUEST)
    assert sorted(where(result)) == [(content, 2), (content, 3)]


def test_exact_code_4490_outranks_4480(cat, tmp_path, os_target):
    content = doc(cat, make_deck(tmp_path / "Radios.pdf", ["Radio overview", "Radio 4480 power figures",
                                                            "Radio 4490 power figures"]))
    ready(cat, os_target, tmp_path)
    assert where(search(cat, os_target, "4490 power figures"))[0] == (content, 3)


def test_a_newer_revision_takes_the_place_of_the_older_one(cat, tmp_path, os_target):
    id_b = doc(cat, make_deck(tmp_path / "Architecture Rev B.pdf", REV_B))
    id_c = doc(cat, make_deck(tmp_path / "Architecture Rev C.pdf", REV_C))
    ready(cat, os_target, tmp_path)
    result = search(cat, os_target, "chip X9 baseband")
    assert where(result)[0] == (id_c, 3)
    assert (id_b, 2) not in where(result)
    both = search(cat, os_target, "chip X9 baseband", filters=SearchFilters(include_older_versions=True))
    older = [hit for hit in both.hits if (hit.content_id, hit.page_number) == (id_b, 2)]
    assert older and older[0].older_version == "Older version: Rev B"
    assert (id_c, 3) in where(both)


def test_a_newer_revision_the_user_cannot_open_never_hides_the_older_one(cat, tmp_path, os_target):
    rev_b = make_deck(tmp_path / "Architecture Rev B.pdf", REV_B)
    rev_c = make_deck(tmp_path / "Architecture Rev C.pdf", REV_C)
    scanned(cat, tmp_path, "open", rev_b)
    scanned(cat, tmp_path, "hr", rev_c, principals=["hr"])
    id_b, id_c = doc(cat, rev_b), doc(cat, rev_c)
    ready(cat, os_target, tmp_path)
    guest = search(cat, os_target, "chip X9 baseband")
    x9 = [hit for hit in guest.hits if (hit.content_id, hit.page_number) == (id_b, 2)]
    assert x9 and x9[0].older_version is None
    assert all(hit.content_id != id_c for hit in guest.hits)
    assert where(search(cat, os_target, "chip X9 baseband", principals=HR))[0] == (id_c, 3)


def test_a_chain_of_revisions_leads_to_the_newest_one_the_user_may_open(cat, tmp_path, os_target):
    rev_a = make_deck(tmp_path / "Architecture Rev A.pdf", REV_A)
    rev_b = make_deck(tmp_path / "Architecture Rev B.pdf", REV_B)
    rev_c = make_deck(tmp_path / "Architecture Rev C.pdf", REV_C)
    scanned(cat, tmp_path, "open", rev_a, rev_b)
    scanned(cat, tmp_path, "hr", rev_c, principals=["hr"])
    id_b, id_c = (doc(cat, rev_a), doc(cat, rev_b), doc(cat, rev_c))[1:]
    ready(cat, os_target, tmp_path)
    assert where(search(cat, os_target, "chip X8 baseband 125W"))[0] == (id_b, 2)
    assert where(search(cat, os_target, "chip X8 baseband 125W", principals=HR))[0] == (id_c, 3)


def test_without_the_embedding_model_search_works_by_words(cat, tmp_path, os_target):
    content = doc(cat, make_deck(tmp_path / "Plan.pdf", PLAN))
    ready(cat, os_target, tmp_path)
    result = search_pieces(cat, os_target, Unavailable(), "budget", principals=GUEST)
    assert sorted(where(result)) == [(content, 2), (content, 3)]
    assert any(step.get("note") == "words only" for step in result.steps)


def test_when_search_is_down_the_reply_says_how_to_start_it(db, tmp_path):
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "out", transcriber=lambda *a: [],
                     index_target=IndexTarget.connect(NOWHERE))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        reply = client.post("/api/search", json={"query": "launch"})
    assert reply.status_code == 503
    assert "docker compose up -d --wait opensearch" in reply.json()["detail"]


def test_ffdrive_search_finds_a_pdf_added_from_the_command_line(cat, tmp_path, os_target, monkeypatch, capsys):
    monkeypatch.setattr(embed, "default_embedder", HashEmbedder)
    data = str(tmp_path / "data")
    assert main(["--data", data, "pdf", "add", str(make_deck(tmp_path / "Plan.pdf", PLAN))]) == 0
    capsys.readouterr()
    assert main(["--data", data, "search", "budget", "quarter", "two"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "1. Plan.pdf, page 3: Budget for quarter two"
