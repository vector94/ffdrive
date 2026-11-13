from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from decks import make_deck
from ffdrive.core.models import PRESENT_STATES
from ffdrive.db.inventory import Inventory
from ffdrive.engines import Engines
from ffdrive.processing.pdfs import add_pdf
from ffdrive.relations.access import AccessRefused, place_access, set_place_access, visible_places
from ffdrive.relations.graph import FIRST_RING, SECOND_RING, NotVisible, neighbourhood, search_files
from ffdrive.relations.relations import (Relation, RelationRefused, due_files, remove_source, run_relations,
                                         write_relations)
from ffdrive.search.outbox import drain_outbox
from ffdrive.storage.scan import scan_place
from ffdrive.web.app import create_app


def _files_by_name(cat) -> dict[str, int]:
    return {row.path.name: row.id for row in Inventory(cat).files(PRESENT_STATES)}


def test_write_relations_orders_undirected_links_checks_rules_and_settles_due(cat, tmp_path):
    root = tmp_path / "team"
    root.mkdir()
    for name in ("alpha.pdf", "beta.pdf", "gamma.pdf"):
        make_deck(root / name, [f"Slide in {name}"])
    scan_place(cat, root, name="Team")
    ids = _files_by_name(cat)
    now = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
    assert set(due_files(cat)) == set(ids.values())

    report = write_relations(cat, "topic-v1", [
        Relation(ids["gamma.pdf"], ids["alpha.pdf"], "same_topic", 0.72, "shared Aurora milestone"),
        Relation(ids["beta.pdf"], ids["alpha.pdf"], "version_of", 0.9, "beta updates alpha"),
    ], now, checked={ids["alpha.pdf"], ids["beta.pdf"], ids["gamma.pdf"]})
    assert (report.added, report.updated, report.removed) == (2, 0, 0)
    assert due_files(cat) == []

    second = write_relations(cat, "topic-v1", [
        Relation(ids["alpha.pdf"], ids["gamma.pdf"], "same_topic", 0.85, "shared Aurora milestone"),
    ], now)
    assert (second.added, second.updated, second.removed) == (0, 1, 1)
    assert remove_source(cat, "topic-v1") == 1

    with pytest.raises(RelationRefused):
        write_relations(cat, "topic-v1", [Relation(ids["alpha.pdf"], ids["alpha.pdf"], "same_topic", 0.5, "self")], now)
    with pytest.raises(RelationRefused):
        write_relations(cat, "topic-v1", [Relation(ids["alpha.pdf"], ids["beta.pdf"], "unknown", 0.5, "bad")], now)


def test_run_relations_finds_duplicates_versions_shared_slides_and_mentions(cat, tmp_path):
    team = tmp_path / "team"
    archive = tmp_path / "archive"
    team.mkdir()
    archive.mkdir()
    rev_a = make_deck(team / "Aurora Plan Rev A.pdf", ["Aurora overview", "Radio unit budget", "Timeline Q2"])
    rev_b = make_deck(team / "Aurora Plan Rev B.pdf", ["Aurora overview", "Radio unit budget revised", "Timeline Q3"])
    (archive / "Aurora Plan Rev B copy.pdf").write_bytes(rev_b.read_bytes())
    summary = make_deck(team / "Executive Summary.pdf",
                        ["Aurora overview", "See Aurora Plan Rev B.pdf for the full budget"])

    for path in (rev_a, rev_b, summary):
        add_pdf(cat, path)
    scan_place(cat, team, name="Team")
    scan_place(cat, archive, name="Archive")

    report = run_relations(cat, datetime(2026, 11, 13, 12, 0, tzinfo=UTC))
    assert report.added >= 3
    ids = _files_by_name(cat)
    graph = neighbourhood(cat, ids["Aurora Plan Rev B.pdf"], "*")
    kinds = {edge.kind for edge in graph.edges}
    assert "same_content" in kinds
    assert "version_of" in kinds
    assert "mentions" in kinds


def test_neighbourhood_caps_two_rings_counts_more_and_keeps_trail(cat, tmp_path):
    root = tmp_path / "team"
    root.mkdir()
    for i in range(16):
        (root / f"note_{i:02d}.md").write_text(f"# Note {i}\nBody {i}\n", encoding="utf-8")
    scan_place(cat, root, name="Team")
    ids = _files_by_name(cat)
    now = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)

    focus = ids["note_00.md"]
    rels = [Relation(focus, ids[f"note_{i:02d}.md"], "same_topic", round(1.0 - i * 0.05, 2), f"link {i}")
            for i in range(1, 11)]
    parent = ids["note_01.md"]
    for j, target in enumerate(range(11, 16), start=1):
        rels.append(Relation(parent, ids[f"note_{target:02d}.md"], "mentions", round(0.9 - j * 0.1, 2), f"step2 {j}"))
    write_relations(cat, "seed", rels, now)

    far_trail = ids["note_15.md"]
    graph = neighbourhood(cat, focus, "*", keep=[far_trail])
    by_id = {node.file_id: node for node in graph.nodes}
    assert sum(1 for n in graph.nodes if n.depth == 1) == FIRST_RING
    assert sum(1 for n in graph.nodes if n.depth == 2 and n.via == parent) == SECOND_RING
    assert by_id[focus].more == 2  # 10 direct links minus 8 on ring 1
    assert by_id[far_trail].depth is None


def test_access_lists_and_view_as_filter_relations_and_passage_search(cat, db, tmp_path, os_target):
    team = tmp_path / "team"
    hr = tmp_path / "hr"
    team.mkdir()
    hr.mkdir()
    public_pdf = make_deck(team / "Public Roadmap.pdf", ["Launch schedule for everyone"])
    secret_pdf = make_deck(hr / "Compensation Plan.pdf", ["Launch schedule bonus bands for HR"])
    add_pdf(cat, public_pdf)
    add_pdf(cat, secret_pdf)
    scan_place(cat, team, name="Team")
    scan_place(cat, hr, name="HR")
    set_place_access(cat, "HR", ["HR-Team"])
    drain_outbox(cat, os_target)

    ids = _files_by_name(cat)
    write_relations(cat, "seed", [
        Relation(ids["Public Roadmap.pdf"], ids["Compensation Plan.pdf"], "same_topic", 0.8, "launch planning"),
    ], datetime(2026, 11, 13, 12, 0, tzinfo=UTC))

    assert dict(place_access(cat)) == {"HR": ["HR-Team"], "Team": ["*"]}
    assert len(visible_places(cat, "guest")) == 1
    assert len(visible_places(cat, "hr-team")) == 2  # case-insensitive viewer match

    with pytest.raises(AccessRefused):
        set_place_access(cat, "HR", ["anna, bob"])
    with pytest.raises(NotVisible):
        neighbourhood(cat, ids["Compensation Plan.pdf"], "guest")

    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                     engines=Engines(embeddings=None, search_index=os_target, answers=None),
                     database_url=db, principals=frozenset({"guest"}))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/viewer").status_code == 200
        guest_files = client.get("/api/relations/files", params={"viewer": "guest"}).json()
        assert [h["name"] for h in guest_files["hits"]] == ["Public Roadmap.pdf"]
        hr_files = client.get("/api/relations/files", params={"viewer": "hr-team"}).json()
        assert {h["name"] for h in hr_files["hits"]} == {"Public Roadmap.pdf", "Compensation Plan.pdf"}

        guest_graph = client.get("/api/relations/graph",
                                 params={"file": ids["Public Roadmap.pdf"], "viewer": "guest"}).json()
        assert [n["name"] for n in guest_graph["nodes"]] == ["Public Roadmap.pdf"]
        hr_graph = client.get("/api/relations/graph",
                              params={"file": ids["Public Roadmap.pdf"], "viewer": "hr-team"}).json()
        assert {n["name"] for n in hr_graph["nodes"]} == {"Public Roadmap.pdf", "Compensation Plan.pdf"}
        assert client.get("/api/relations/graph",
                          params={"file": ids["Compensation Plan.pdf"], "viewer": "guest"}).status_code == 404

        default_search = client.post("/api/search", json={"query": "Launch schedule"}).json()
        assert [h["name"] for h in default_search["hits"]] == ["Public Roadmap.pdf"]
        assert default_search["hits"][0]["file_id"] == ids["Public Roadmap.pdf"]

        hr_search = client.post("/api/search", json={"query": "Launch schedule", "view_as": "hr-team"}).json()
        assert {h["name"] for h in hr_search["hits"]} == {"Public Roadmap.pdf", "Compensation Plan.pdf"}
