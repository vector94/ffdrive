from __future__ import annotations

import pytest

from decks import make_deck
from ffdrive.core.models import PRESENT_STATES
from ffdrive.processing.pdfs import add_pdf
from ffdrive.storage.inventory import Inventory
from ffdrive.storage.relation_map import FIRST_RING, SECOND_RING, NotVisible, find_files, neighbourhood
from ffdrive.storage.scan import scan_place


def _files_by_name(cat) -> dict[str, int]:
    return {row.path.name: row.id for row in Inventory(cat).files(PRESENT_STATES)}


def _link(cat, a: int, b: int, kind: str = "shares_slides", strength: float = 0.8, evidence: str = "shared") -> None:
    if kind in ("same_content", "shares_slides") and a > b:
        a, b = b, a
    cat.connection.execute(
        "INSERT INTO relations (from_file, to_file, kind, strength, evidence, computed_at) "
        "VALUES (%s, %s, %s, %s, %s, now())",
        (a, b, kind, strength, evidence),
    )


def test_the_map_shows_the_8_strongest_links_then_4_for_each_neighbour(cat, tmp_path):
    root = tmp_path / "team"
    root.mkdir()
    for i in range(16):
        (root / f"note_{i:02d}.md").write_text(f"# Note {i}\nBody {i}\n", encoding="utf-8")
    scan_place(cat, root, name="Team")
    ids = _files_by_name(cat)

    focus = ids["note_00.md"]
    for i in range(1, 11):
        _link(cat, focus, ids[f"note_{i:02d}.md"], "shares_slides", round(1.0 - i * 0.05, 2), f"link {i}")
    parent = ids["note_01.md"]
    for j, target in enumerate(range(11, 16), start=1):
        _link(cat, parent, ids[f"note_{target:02d}.md"], "mentions", round(0.9 - j * 0.1, 2), f"step2 {j}")

    graph = neighbourhood(cat, focus, frozenset({"*"}))
    by_id = {node.file_id: node for node in graph.nodes}
    assert sum(1 for n in graph.nodes if n.depth == 1) == FIRST_RING
    assert sum(1 for n in graph.nodes if n.depth == 2 and n.via == parent) == SECOND_RING
    assert by_id[focus].more == 2  # 10 direct links minus 8 on ring 1
    assert by_id[parent].more == 1  # 5 links outward minus 4 placed on ring 2


def test_a_file_in_a_closed_place_is_never_shown_nor_walked_through(cat, tmp_path):
    open_one = tmp_path / "open_one"
    hr = tmp_path / "hr"
    open_two = tmp_path / "open_two"
    for folder in (open_one, hr, open_two):
        folder.mkdir()
    make_deck(open_one / "A.pdf", ["Slide A"])
    make_deck(hr / "B.pdf", ["Slide B"])
    make_deck(open_two / "C.pdf", ["Slide C"])
    scan_place(cat, open_one, name="Open 1")
    scan_place(cat, hr, name="HR")
    scan_place(cat, open_two, name="Open 2")
    Inventory(cat).set_place_access("HR", ["hr"])

    ids = _files_by_name(cat)
    _link(cat, ids["A.pdf"], ids["B.pdf"])
    _link(cat, ids["B.pdf"], ids["C.pdf"])

    public_map = neighbourhood(cat, ids["A.pdf"], frozenset({"*"}))
    assert [n.name for n in public_map.nodes] == ["A.pdf"]
    assert public_map.edges == []

    hr_map = neighbourhood(cat, ids["A.pdf"], frozenset({"*", "hr"}))
    assert {n.name for n in hr_map.nodes} == {"A.pdf", "B.pdf", "C.pdf"}


def test_a_closed_focus_is_refused(cat, tmp_path):
    hr = tmp_path / "hr"
    hr.mkdir()
    make_deck(hr / "Secret.pdf", ["Secret slide"])
    scan_place(cat, hr, name="HR")
    Inventory(cat).set_place_access("HR", ["hr"])
    secret_id = _files_by_name(cat)["Secret.pdf"]

    with pytest.raises(NotVisible):
        neighbourhood(cat, secret_id, frozenset({"*"}))
    assert neighbourhood(cat, secret_id, frozenset({"*", "hr"})).focus == secret_id


def test_trail_files_stay_on_the_map(cat, tmp_path):
    root = tmp_path / "team"
    hr = tmp_path / "hr"
    root.mkdir()
    hr.mkdir()
    (root / "Focus.md").write_text("Focus", encoding="utf-8")
    (root / "Earlier.md").write_text("Earlier", encoding="utf-8")
    (hr / "Closed.md").write_text("Closed", encoding="utf-8")
    scan_place(cat, root, name="Team")
    scan_place(cat, hr, name="HR")
    Inventory(cat).set_place_access("HR", ["hr"])

    ids = _files_by_name(cat)
    graph = neighbourhood(cat, ids["Focus.md"], frozenset({"*"}), keep=[ids["Earlier.md"], ids["Closed.md"]])
    by_name = {n.name: n for n in graph.nodes}
    assert set(by_name) == {"Focus.md", "Earlier.md"}
    assert by_name["Earlier.md"].depth is None


def test_finding_files_by_name_title_or_text_with_a_snippet(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    by_name = make_deck(team / "Aurora_Schedule.pdf", ["Plain first slide"])
    by_title = make_deck(team / "Deck1.pdf", ["Unrelated text"])
    by_text = make_deck(team / "Deck2.pdf", ["The baseband unit uses carrier aggregation across three bands."])
    for path in (by_name, by_title, by_text):
        add_pdf(cat, path)
    scan_place(cat, team, name="Team")
    ids = _files_by_name(cat)
    cat.connection.execute("UPDATE files SET title = 'Quarterly Budget Forecast' WHERE id = %s", (ids["Deck1.pdf"],))

    who = frozenset({"*"})
    name_hits = find_files(cat, "Aurora", who)
    assert [(h.name, h.matched_in) for h in name_hits] == [("Aurora_Schedule.pdf", "name")]

    title_hits = find_files(cat, "Forecast", who)
    assert [(h.name, h.matched_in) for h in title_hits] == [("Deck1.pdf", "title")]

    text_hits = find_files(cat, "carrier aggregation", who)
    assert [(h.name, h.matched_in) for h in text_hits] == [("Deck2.pdf", "text")]
    assert text_hits[0].snippet is not None and "carrier aggregation" in text_hits[0].snippet

    assert find_files(cat, "?!...", who) == []
