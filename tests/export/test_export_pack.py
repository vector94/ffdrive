import io
import json
import time
import zipfile
from datetime import UTC, datetime

import pytest
import yaml
from fastapi.testclient import TestClient

from decks import make_deck
from signing_in import signed_in
from ffdrive.core.models import PRESENT_STATES
from ffdrive.engines import Engines
from ffdrive.export.group import AS_IS, NOT_READ, PART_CHARS, READ, ExportRefused, check_choice, gather
from ffdrive.export.pack import write_pack
from ffdrive.processing.pdfs import add_pdf
from ffdrive.storage.inventory import Inventory
from ffdrive.storage.relation_map import NotVisible
from ffdrive.storage.relations import KINDS, run_relations
from ffdrive.storage.scan import scan_place
from ffdrive.web.app import create_app

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)


@pytest.fixture
def ids(cat, tmp_path):
    """A summary that names a plan and a budget note; the plan has an older revision and a copy in an archive; another
    source relates the summary to a file only HR may view, more strongly than any name it mentions."""
    team, archive, hr = (tmp_path / name for name in ("team", "archive", "hr"))
    for folder in (team, archive, hr):
        folder.mkdir()
    rev_a = make_deck(team / "Aurora Plan Rev A.pdf", ["Aurora overview", "Radio unit budget", "Timeline Q2"])
    rev_b = make_deck(team / "Aurora Plan Rev B.pdf", ["Aurora overview", "Radio unit budget revised", "Timeline Q3"])
    (archive / "Aurora Plan Rev B copy.pdf").write_bytes(rev_b.read_bytes())
    summary = make_deck(team / "Executive Summary.pdf", ["Aurora summary", "See Aurora Plan Rev B.pdf",
                                                         "Costs: Budget Notes.pdf"])
    make_deck(team / "Budget Notes.pdf", ["Costs per radio unit"])
    rows = [f"T-{n:03d},X9,{n * 10},open" for n in range(1, 201)]
    (team / "Radio Costs.csv").write_text("\n".join(["test,module,target,status", *rows]) + "\n")
    secret = make_deck(hr / "Bonus Bands.pdf", ["Bonus bands"])
    for path in (rev_a, rev_b, summary, secret):
        add_pdf(cat, path)
    for folder, name in ((team, "Team"), (archive, "Archive"), (hr, "HR")):
        scan_place(cat, folder, name=name)
    Inventory(cat).set_place_access("HR", ["HR-Team"])
    run_relations(cat, NOW)
    found = {row.path.name: row.id for row in Inventory(cat).files(PRESENT_STATES)}
    cat.connection.execute(
        "INSERT INTO relations (from_file, to_file, kind, strength, evidence, source, computed_at) "
        "VALUES (%s, %s, 'mentions', 0.8, 'Aurora pay', 'seed', %s)",
        (found["Executive Summary.pdf"], found["Bonus Bands.pdf"], NOW))
    return found


def _names(members) -> list[list[str]]:
    return [[row.path.name for row in member.files] for member in members]


def test_the_map_is_followed_step_by_step_and_copies_are_one_document(cat, ids):
    one_step = gather(cat, check_choice([ids["Executive Summary.pdf"]], 1, KINDS, 0.0, False), "anna", {"*"})
    assert _names(one_step.documents) == [["Executive Summary.pdf"], ["Aurora Plan Rev B.pdf"], ["Budget Notes.pdf"]]
    two = gather(cat, check_choice([ids["Executive Summary.pdf"]], 2, KINDS, 0.0, False), "anna", {"*"})
    assert _names(two.documents) == [["Executive Summary.pdf"], ["Aurora Plan Rev B.pdf", "Aurora Plan Rev B copy.pdf"],
                                     ["Budget Notes.pdf"], ["Aurora Plan Rev A.pdf"]]
    summary, plan, notes, older = two.documents
    assert (summary.text, len(summary.pieces), notes.text) == (READ, 3, NOT_READ)
    assert (plan.reached.kind, plan.reached_from, older.reached.kind, older.reached_from) == (
        "mentions", "D01", "version_of", "D02")
    assert {(link.from_doc, link.to_doc, link.kind) for link in two.links} >= {
        ("D01", "D02", "mentions"), ("D01", "D03", "mentions"), ("D02", "D04", "version_of")}


def test_newest_only_leaves_older_versions_out_and_a_viewer_sees_only_their_files(cat, ids):
    newest = gather(cat, check_choice([ids["Executive Summary.pdf"]], 2, KINDS, 0.0, True), "anna", {"*"})
    assert [(member.main.path.name, member.newer) for member in newest.left_out] == [("Aurora Plan Rev A.pdf", "D02")]
    assert all("D04" not in (link.from_doc, link.to_doc) for link in newest.links)
    hr = gather(cat, check_choice([ids["Executive Summary.pdf"]], 1, ("mentions",), 0.6, False), "hr", {"*", "HR-Team"})
    assert _names(hr.documents) == [["Executive Summary.pdf"], ["Bonus Bands.pdf"]]
    with pytest.raises(NotVisible):
        gather(cat, check_choice([ids["Bonus Bands.pdf"]], 1, KINDS, 0.0, False), "anna", {"*"})
    with pytest.raises(ExportRefused, match="at most 3 steps"):
        check_choice([ids["Executive Summary.pdf"]], 4, KINDS, 0.0, False)


def test_a_plain_text_file_goes_in_as_it_is_in_parts_of_whole_lines(cat, ids, tmp_path):
    group = gather(cat, check_choice([ids["Radio Costs.csv"]], 0, KINDS, 0.0, False), "anna", {"*"})
    [table] = group.documents
    assert table.text == AS_IS and [(part.first, part.last) for part in table.lines] == [(1, 83), (84, 162),
                                                                                      (163, 201)]
    assert all(len(part.text) <= PART_CHARS for part in table.lines)
    write_pack(group, tmp_path / "pack.zip", NOW)
    pack = zipfile.ZipFile(tmp_path / "pack.zip")
    document = pack.read("documents/D01-radio-costs.md").decode()
    assert "## Lines 84–162\n\n```csv\nT-083,X9,830,open\n" in document
    chunks = [json.loads(line) for line in pack.read("chunks.jsonl").decode().splitlines()]
    assert [chunk["cite"] for chunk in chunks] == ["Radio Costs.csv, lines 1–83", "Radio Costs.csv, lines 84–162",
                                                   "Radio Costs.csv, lines 163–201"]


def app(db, tmp_path, principals=frozenset({"*"})):
    return create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out", principals=principals,
                      engines=Engines(embeddings=None, search_index=None, answers=None), database_url=db)


@pytest.fixture
def client(db, tmp_path):
    with TestClient(app(db, tmp_path), base_url="http://127.0.0.1") as c:
        yield signed_in(c)


def test_the_pack_holds_a_readme_documents_chunks_and_the_graph(client, ids, tmp_path):
    params = {"seed": ids["Executive Summary.pdf"], "steps": 2, "newest_only": True}
    plan = client.get("/api/export/plan", params=params).json()
    assert [(d["id"], d["name"], d["text"]) for d in plan["documents"]] == [
        ("D01", "Executive Summary.pdf", "read"), ("D02", "Aurora Plan Rev B.pdf", "read"),
        ("D03", "Budget Notes.pdf", "not read")]
    assert plan["documents"][1]["copies"] == 1 and plan["left_out"][0]["newer"] == "D02"
    assert plan["file_name"].startswith("ffdrive-export-executive-summary-")
    reply = client.get("/api/export/pack", params=params)
    assert reply.headers["content-type"] == "application/zip"
    pack = zipfile.ZipFile(io.BytesIO(reply.content))
    assert sorted(pack.namelist()) == ["README.md", "chunks.jsonl", "documents/D01-executive-summary.md",
                                       "documents/D02-aurora-plan-rev-b.md", "documents/D03-budget-notes.md",
                                       "graph.json"]
    readme = pack.read("README.md").decode()
    assert "1. **D01 Executive Summary.pdf** (pdf, Team / Executive Summary.pdf): the export starts from it." in readme
    assert "    D01 -->|mentions| D02" in readme and "- D04 Aurora Plan Rev A.pdf (Team / Aurora Plan Rev A.pdf)" in readme
    front = yaml.safe_load(pack.read("documents/D02-aurora-plan-rev-b.md").decode().split("---\n")[1])
    assert front["copies"] == [{"place": "Archive", "path": "Aurora Plan Rev B copy.pdf"}]
    assert front["reached"].startswith("D01 mentions D02 (")
    chunks = [json.loads(line) for line in pack.read("chunks.jsonl").decode().splitlines()]
    assert chunks[1]["cite"] == "Executive Summary.pdf, page 2" and chunks[1]["text"] == "See Aurora Plan Rev B.pdf"
    graph = json.loads(pack.read("graph.json"))
    assert graph["documents"][2]["why_no_text"] == "not added to the library yet, so its text is not read"
    assert {"from": "D01", "to": "D03", "kind": "mentions"}.items() <= next(
        r for r in graph["relations"] if r["to"] == "D03").items()
    assert list((tmp_path / "data" / "work" / "exports").iterdir()) == []  # made for the download, deleted once sent


def test_reading_the_documents_not_read_puts_their_text_in_the_next_export(client, ids):
    params = {"seed": ids["Executive Summary.pdf"], "steps": 1}
    assert client.post("/api/export/read", params=params).json() == {"queued": ["Budget Notes.pdf"]}
    end = time.monotonic() + 120
    while not all(job["status"] in ("done", "failed") for job in client.get("/api/jobs").json()):
        assert time.monotonic() < end, "reading did not finish"
        time.sleep(0.2)
    notes = client.get("/api/export/plan", params=params).json()["documents"][2]
    assert (notes["name"], notes["text"], notes["parts"]) == ("Budget Notes.pdf", "read", 1)


def test_a_file_the_viewer_may_not_view_or_no_file_is_refused(client, ids, db, tmp_path):
    assert client.get("/api/export/plan", params={"seed": ids["Bonus Bands.pdf"]}).status_code == 404
    refused = client.get("/api/export/plan")
    assert (refused.status_code, refused.json()["detail"]) == (400, "choose at least one file to start from")
    with signed_in(TestClient(app(db, tmp_path, frozenset({"HR-Team"})), base_url="http://127.0.0.1")) as hr:
        assert hr.get("/api/export/plan", params={"seed": ids["Bonus Bands.pdf"]}).status_code == 200
