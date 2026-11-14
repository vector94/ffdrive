"""Search: words, meaning and pictures, permissions inside every list, versions, and the final check."""
import pytest
from fastapi.testclient import TestClient

from conftest import NOWHERE, place_with
from decks import REV_A, REV_B, REV_C, make_deck, make_pdf_with_meta
from fakes import speaking, use_engines
from signing_in import signed_in
from ffdrive.cli import main
from ffdrive.engines.embeddings.hashing import HashEmbedder
from ffdrive.engines.embeddings.interface import EmbedderUnavailable
from ffdrive.search.vectors import embed_pending
from ffdrive.storage.inventory import Inventory
from ffdrive.processing.library import time_param
from ffdrive.engines.search_index.opensearch import OpenSearchIndex
from ffdrive.search.outbox import drain_outbox
from ffdrive.processing.pdfs import add_pdf
from ffdrive.storage.scan import scan_place
from ffdrive.search.search import SearchFilters, search_pieces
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
    handbook = make_deck(tmp_path / "HR handbook.pdf", [f"Launch plan launch plan for {w}" for w in words])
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


def test_a_place_chosen_keeps_an_older_revision_found_there_rather_than_a_newer_one_elsewhere(cat, tmp_path,
                                                                                             os_target):
    rev_b = make_deck(tmp_path / "Architecture Rev B.pdf", REV_B)
    rev_c = make_deck(tmp_path / "Architecture Rev C.pdf", REV_C)
    scanned(cat, tmp_path, "leaver drive", rev_b)
    scanned(cat, tmp_path, "team site", rev_c)
    id_b, id_c = doc(cat, rev_b), doc(cat, rev_c)
    ready(cat, os_target, tmp_path)
    for older in (False, True):
        result = search(cat, os_target, "chip X9 baseband",
                        filters=SearchFilters(places=["leaver drive"], include_older_versions=older))
        x9 = [hit for hit in result.hits if (hit.content_id, hit.page_number) == (id_b, 2)]
        assert x9 and x9[0].older_version == "Older version: Rev B"  # where it was found, said to be older
        assert all(hit.content_id != id_c for hit in result.hits)  # never the newer copy from the team site
    assert where(search(cat, os_target, "chip X9 baseband"))[0] == (id_c, 3)  # no place chosen: the newest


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
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                     engines=speaking(search_index=OpenSearchIndex.connect(NOWHERE)))
    with signed_in(TestClient(app, base_url="http://127.0.0.1")) as client:
        reply = client.post("/api/search", json={"query": "launch"})
    assert reply.status_code == 503
    assert "docker compose up -d --wait opensearch" in reply.json()["detail"]


def test_ffdrive_search_finds_a_pdf_added_from_the_command_line(cat, tmp_path, os_target, monkeypatch, capsys):
    use_engines(monkeypatch, embeddings=HashEmbedder)
    data = str(tmp_path / "data")
    assert main(["--data", data, "pdf", "add", str(make_deck(tmp_path / "Plan.pdf", PLAN))]) == 0
    capsys.readouterr()
    assert main(["--data", data, "search", "budget", "quarter", "two"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "1. Plan.pdf, page 3: Budget for quarter two"


REV_A_SAME = ["Title: Radio 4490 draft", "Baseband: Radio 4490 uses chip X9 at 120W", "Legacy appendix"]  # as Rev B


def test_a_slide_unchanged_in_between_still_gives_way_to_the_newest_revision(cat, tmp_path, os_target):
    id_a = doc(cat, make_deck(tmp_path / "Architecture Rev A.pdf", REV_A_SAME))
    id_b = doc(cat, make_deck(tmp_path / "Architecture Rev B.pdf", REV_B))
    id_c = doc(cat, make_deck(tmp_path / "Architecture Rev C.pdf", REV_C))
    ready(cat, os_target, tmp_path)
    chip = where(search(cat, os_target, "chip X9 baseband"))
    assert chip[0] == (id_c, 3)
    assert not {(id_a, 2), (id_b, 2)} & set(chip)  # the X9 slide, kept in Rev B, changed in Rev C
    legacy = search(cat, os_target, "Legacy appendix")
    assert all(hit.content_id == id_c for hit in legacy.hits)  # Rev B kept it, Rev C dropped it


def test_an_unchanged_slide_shows_once_from_the_newest_revision(cat, tmp_path, os_target):
    for name, pages in (("Rev A", REV_A_SAME), ("Rev B", REV_B), ("Rev C", REV_C)):
        doc(cat, make_deck(tmp_path / f"Architecture {name}.pdf", pages))
    ready(cat, os_target, tmp_path)
    titles = [hit for hit in search(cat, os_target, "Title Radio 4490").hits if hit.slide_text.startswith("Title")]
    assert [hit.name for hit in titles] == ["Architecture Rev C.pdf"]


def test_a_document_number_finds_its_document(cat, tmp_path, os_target):
    numbered = doc(cat, make_pdf_with_meta(tmp_path / "Radio guide.pdf", subject="1/155 19-FGC 101 0490",
                                           pages=("Radio overview", "Power budget", "Cooling plan")))
    doc(cat, make_deck(tmp_path / "Other.pdf", ["Radio overview", "Power budget", "Cooling plan"]))
    ready(cat, os_target, tmp_path)
    hits = search(cat, os_target, "1/155 19-FGC 101 0490").hits
    assert hits and hits[0].content_id == numbered


def test_a_restricted_place_is_never_named_or_searchable_by_a_guest(cat, tmp_path, os_target):
    pdf = make_deck(tmp_path / "Pay scales.pdf", ["Pay scales 2026", "Bonus rules"])
    scanned(cat, tmp_path, "team", pdf)
    scanned(cat, tmp_path, "HR layoffs 2027", pdf, principals=["hr"])
    doc(cat, pdf)
    ready(cat, os_target, tmp_path)
    guest = search(cat, os_target, "pay scales")
    assert guest.hits and all("HR layoffs 2027" not in hit.places for hit in guest.hits)
    assert search(cat, os_target, "pay scales", filters=SearchFilters(places=["HR layoffs 2027"])).hits == []
    hr = search(cat, os_target, "pay scales", principals=HR, filters=SearchFilters(places=["HR layoffs 2027"]))
    assert hr.hits and "HR layoffs 2027" in hr.hits[0].places


class Recording:
    """An OpenSearch client that remembers every search body it is sent."""

    def __init__(self, client):
        self.client, self.bodies = client, []

    def search(self, **kwargs):
        self.bodies.append(kwargs["body"])
        return self.client.search(**kwargs)


def test_the_permission_filter_sits_inside_every_list_never_after(cat, tmp_path, os_target):
    doc(cat, make_deck(tmp_path / "Plan.pdf", PLAN))
    ready(cat, os_target, tmp_path)
    spy = Recording(os_target.client)
    search_pieces(cat, OpenSearchIndex(spy, os_target.index, os_target.pipeline), HashEmbedder(), "budget",
                  principals=GUEST)
    [body] = spy.bodies
    allowed = {"terms": {"allowed_principals": ["*", "guest"]}}
    hybrid = body["query"]["hybrid"]
    assert "post_filter" not in body
    assert allowed in hybrid["filter"]["bool"]["filter"]
    knn = [q["knn"] for q in hybrid["queries"] if "knn" in q]
    assert len(knn) == 2 and all(allowed in list(clause.values())[0]["filter"]["bool"]["filter"] for clause in knn)


def test_a_search_engine_that_answers_with_an_error_is_explained(cat, tmp_path, os_target):
    from ffdrive.search.search import SearchUnavailable

    doc(cat, make_deck(tmp_path / "Plan.pdf", PLAN))
    missing = OpenSearchIndex(os_target.client, f"{os_target.index}_missing", os_target.pipeline)
    with pytest.raises(SearchUnavailable, match="reindex"):
        search_pieces(cat, missing, HashEmbedder(), "budget", principals=GUEST)


def test_ffdrive_search_says_when_it_searched_by_words_only(cat, tmp_path, os_target, monkeypatch, capsys):
    use_engines(monkeypatch, embeddings=Unavailable)
    data = str(tmp_path / "data")
    assert main(["--data", data, "pdf", "add", str(make_deck(tmp_path / "Plan.pdf", PLAN))]) == 0
    capsys.readouterr()
    assert main(["--data", data, "search", "budget"]) == 0
    assert "uv run ffdrive index" in capsys.readouterr().err


def test_documents_and_pictures_are_found_and_the_kind_filter_tells_them_apart(cat, documents, tmp_path, os_target):
    from ffdrive.processing.documents import add_document

    report = cat.get_slide(add_document(cat, documents.files[".docx"], data_dir=tmp_path / "data")[0]).origin_source_id
    poster = cat.get_slide(add_document(cat, documents.files[".png"], data_dir=tmp_path / "data")[0]).origin_source_id
    doc(cat, make_deck(tmp_path / "Plan.pdf", PLAN))
    ready(cat, os_target, tmp_path)
    assert {report, poster} <= {hit.content_id for hit in search(cat, os_target, "launch plan").hits}
    found = {kind: {hit.content_id for hit in search(cat, os_target, "launch plan",
                                                     filters=SearchFilters(kinds=[kind])).hits}
             for kind in ("document", "image")}
    assert found == {"document": {report}, "image": {poster}}


def test_the_search_page_may_ask_for_documents_and_pictures(db, tmp_path):
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "out", engines=speaking())
    with signed_in(TestClient(app, base_url="http://127.0.0.1")) as client:
        reply = client.post("/api/search", json={"query": "launch", "kinds": ["pdf", "pptx", "document", "image"]})
    assert reply.status_code == 503  # understood; search is off in this app, as no index was given


def test_a_hit_names_the_scanned_file_it_came_from_when_the_viewer_may_open_it(cat, tmp_path):
    from ffdrive.core.models import PRESENT_STATES
    from ffdrive.search.search import first_visible_files

    open_pdf = make_deck(tmp_path / "Open.pdf", ["Open slide"])
    app_only_pdf = make_deck(tmp_path / "AppOnly.pdf", ["Added only in the app"])
    hr_pdf = make_deck(tmp_path / "Secret.pdf", ["HR slide"])

    open_cid = doc(cat, open_pdf)
    app_cid = doc(cat, app_only_pdf)
    hr_cid = doc(cat, hr_pdf)

    scanned(cat, tmp_path, "Team", open_pdf)
    scanned(cat, tmp_path, "HR", hr_pdf, principals=["hr"])

    files = {row.path.name: row.id for row in Inventory(cat).files(PRESENT_STATES)}
    all_cids = {open_cid, app_cid, hr_cid}

    assert first_visible_files(cat, all_cids, ["*"]) == {open_cid: files["Open.pdf"]}
    assert first_visible_files(cat, all_cids, ["*", "hr"]) == {
        open_cid: files["Open.pdf"],
        hr_cid: files["Secret.pdf"],
    }
