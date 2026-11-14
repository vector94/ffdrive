from __future__ import annotations

from datetime import UTC, datetime

from decks import make_deck
from ffdrive.core.models import PRESENT_STATES
from ffdrive.processing.pdfs import add_pdf
from ffdrive.storage.inventory import Inventory
from ffdrive.storage.relation_map import neighbourhood
from ffdrive.storage.relations import Relation, RelationsReport, find_relations, run_relations
from ffdrive.storage.scan import scan_place


def _files_by_name(cat) -> dict[str, int]:
    return {row.path.name: row.id for row in Inventory(cat).files(PRESENT_STATES)}


def test_undirected_relations_put_the_smaller_file_first():
    assert Relation(9, 3, "same_content", 1.0, "identical file bytes").stored() == Relation(
        3, 9, "same_content", 1.0, "identical file bytes"
    )
    assert Relation(9, 3, "shares_slides", 0.5, "2 shared slides").stored() == Relation(
        3, 9, "shares_slides", 0.5, "2 shared slides"
    )
    assert Relation(9, 3, "version_of", 0.9, "newer version").stored() == Relation(
        9, 3, "version_of", 0.9, "newer version"
    )
    assert Relation(9, 3, "mentions", 0.75, "mentions document ABCD").stored() == Relation(
        9, 3, "mentions", 0.75, "mentions document ABCD"
    )
    assert Relation(9, 3, "part_of", 0.98, "part of full.mp4, 00:10 to 01:00").stored() == Relation(
        9, 3, "part_of", 0.98, "part of full.mp4, 00:10 to 01:00"
    )


def test_run_relations_finds_duplicates_versions_shared_slides_and_mentions(cat, tmp_path):
    team = tmp_path / "team"
    archive = tmp_path / "archive"
    team.mkdir()
    archive.mkdir()
    rev_a = make_deck(team / "Aurora Plan Rev A.pdf", ["Aurora overview", "Radio unit budget", "Timeline Q2"])
    rev_b = make_deck(team / "Aurora Plan Rev B.pdf", ["Aurora overview", "Radio unit budget revised", "Timeline Q3"])
    (archive / "Aurora Plan Rev B copy.pdf").write_bytes(rev_b.read_bytes())
    summary = make_deck(
        team / "Executive Summary.pdf",
        ["Aurora overview", "See Aurora Plan Rev B.pdf for the full budget"],
    )

    for path in (rev_a, rev_b, summary):
        add_pdf(cat, path)
    scan_place(cat, team, name="Team")
    scan_place(cat, archive, name="Archive")

    report = run_relations(cat, datetime(2026, 11, 13, 12, 0, tzinfo=UTC))
    assert report.added >= 3
    ids = _files_by_name(cat)
    graph = neighbourhood(cat, ids["Aurora Plan Rev B.pdf"], frozenset({"*"}))
    kinds = {edge.kind for edge in graph.edges}
    assert {"same_content", "version_of", "mentions"} <= kinds


def test_copies_are_linked_as_the_same_content(cat, tmp_path):
    team = tmp_path / "team"
    archive = tmp_path / "archive"
    team.mkdir()
    archive.mkdir()
    kept = make_deck(team / "Roadmap.pdf", ["Quarter one", "Quarter two"])
    (archive / "Roadmap copy.pdf").write_bytes(kept.read_bytes())

    # Also two files with different bytes but identical content_sha256:
    (team / "Notes A.txt").write_text("alpha", encoding="utf-8")
    (archive / "Notes B.txt").write_text("alpha  ", encoding="utf-8")

    scan_place(cat, team, name="Team", kind="shared_site")
    scan_place(cat, archive, name="Archive", kind="folder")
    ids = _files_by_name(cat)
    cat.connection.execute(
        "UPDATE contents SET content_sha256 = %s, content_method = 'text' WHERE id IN ("
        "SELECT content_id FROM files WHERE id = ANY(%s))",
        ("c" * 64, [ids["Notes A.txt"], ids["Notes B.txt"]]),
    )

    found = {(r.from_file, r.to_file, r.kind): r for r in find_relations(cat)}
    pair_bytes = tuple(sorted((ids["Roadmap.pdf"], ids["Roadmap copy.pdf"]))) + ("same_content",)
    pair_content = tuple(sorted((ids["Notes A.txt"], ids["Notes B.txt"]))) + ("same_content",)
    assert (found[pair_bytes].strength, found[pair_bytes].evidence) == (1.0, "identical file bytes")
    assert (found[pair_content].strength, found[pair_content].evidence) == (1.0, "identical content")


def test_a_newer_revision_points_to_the_older_one(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    rev_b = make_deck(team / "Architecture Rev B.pdf", ["Core network"])
    rev_c = make_deck(team / "Architecture Rev C.pdf", ["Core network updated"])
    scan_place(cat, team, name="Team")
    ids = _files_by_name(cat)

    found = {(r.from_file, r.to_file, r.kind): r for r in find_relations(cat)}
    rel = found[(ids["Architecture Rev C.pdf"], ids["Architecture Rev B.pdf"], "version_of")]
    assert (rel.strength, rel.evidence) == (0.9, "rev C updates rev B")
    assert (ids["Architecture Rev B.pdf"], ids["Architecture Rev C.pdf"], "version_of") not in found

    # Without older revision label -> "rev C updates an earlier version"; without either -> "newer version"
    cat.connection.execute("UPDATE files SET revision = NULL WHERE id = %s", (ids["Architecture Rev B.pdf"],))
    rel_one = {(r.from_file, r.to_file, r.kind): r for r in find_relations(cat)}[
        (ids["Architecture Rev C.pdf"], ids["Architecture Rev B.pdf"], "version_of")
    ]
    assert rel_one.evidence == "rev C updates an earlier version"

    cat.connection.execute("UPDATE files SET revision = NULL WHERE id = %s", (ids["Architecture Rev C.pdf"],))
    rel_none = {(r.from_file, r.to_file, r.kind): r for r in find_relations(cat)}[
        (ids["Architecture Rev C.pdf"], ids["Architecture Rev B.pdf"], "version_of")
    ]
    assert rel_none.evidence == "newer version"


def test_files_sharing_slides_are_linked_by_how_many_they_share(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    deck = make_deck(team / "Master Deck.pdf", [f"Slide number {i}" for i in range(1, 11)])
    slide_ids = add_pdf(cat, deck)

    # Three fake recordings in storage with spans pointing to 1, 2, and 10 slides:
    for idx, name in enumerate(("Brief.mp4", "Half.mp4", "Full.mp4"), start=1):
        (team / name).write_bytes(f"video-{idx}".encode())
    scan_place(cat, team, name="Team")
    ids = _files_by_name(cat)

    def content_of(file_id: int) -> int:
        return cat.connection.execute("SELECT content_id FROM files WHERE id = %s", (file_id,)).fetchone()[0]

    # Brief.mp4 has 10 distinct slides (1 shared with Master Deck + 9 own) -> 1/10 = 0.10 -> clamped to 0.25, "1 shared slide"
    brief_cid = content_of(ids["Brief.mp4"])
    cat.connection.execute(
        "INSERT INTO spans (content_id, slide_id, kind, start_s, end_s) VALUES (%s, %s, 'slide', 0, 10)",
        (brief_cid, slide_ids[0]),
    )
    for k in range(9):
        own = cat.add_slide(brief_cid, phash=1000 + k, text=f"Own {k}")
        cat.connection.execute(
            "INSERT INTO spans (content_id, slide_id, kind, start_s, end_s) VALUES (%s, %s, 'slide', %s, %s)",
            (brief_cid, own, 10 + k, 11 + k),
        )

    # Half.mp4 has 4 slides (2 shared with Master Deck + 2 own) -> 2/4 = 0.5 -> "2 shared slides"
    half_cid = content_of(ids["Half.mp4"])
    for k in range(2):
        cat.connection.execute(
            "INSERT INTO spans (content_id, slide_id, kind, start_s, end_s) VALUES (%s, %s, 'slide', %s, %s)",
            (half_cid, slide_ids[k], k * 10, (k + 1) * 10),
        )
        own = cat.add_slide(half_cid, phash=2000 + k, text=f"Half own {k}")
        cat.connection.execute(
            "INSERT INTO spans (content_id, slide_id, kind, start_s, end_s) VALUES (%s, %s, 'slide', %s, %s)",
            (half_cid, own, 30 + k, 31 + k),
        )

    # Full.mp4 shares all 4 of its 4 slides with Master Deck -> 4/4 = 1.0 -> clamped to 0.95, "4 shared slides"
    full_cid = content_of(ids["Full.mp4"])
    for k in range(4):
        cat.connection.execute(
            "INSERT INTO spans (content_id, slide_id, kind, start_s, end_s) VALUES (%s, %s, 'slide', %s, %s)",
            (full_cid, slide_ids[k], k * 10, (k + 1) * 10),
        )

    found = {(r.from_file, r.to_file, r.kind): r for r in find_relations(cat)}
    deck_id = ids["Master Deck.pdf"]
    brief_rel = found[tuple(sorted((deck_id, ids["Brief.mp4"]))) + ("shares_slides",)]
    half_rel = found[tuple(sorted((deck_id, ids["Half.mp4"]))) + ("shares_slides",)]
    full_rel = found[tuple(sorted((deck_id, ids["Full.mp4"]))) + ("shares_slides",)]

    assert (brief_rel.strength, brief_rel.evidence) == (0.25, "1 shared slide")
    assert (half_rel.strength, half_rel.evidence) == (0.5, "2 shared slides")
    assert (full_rel.strength, full_rel.evidence) == (0.95, "4 shared slides")


def test_a_file_naming_another_by_document_number_or_name_mentions_it(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    spec = make_deck(team / "Spec.pdf", ["Radio frame structure"])
    roadmap = make_deck(team / "Quarter6.pdf", ["Release milestones"])
    short = make_deck(team / "Short.pdf", ["Short name and short code"])
    reader = make_deck(
        team / "Notes.pdf",
        ["Please check LZN-9010 and Quarter6 and ABC and Short before Friday."],
    )
    for path in (spec, roadmap, short, reader):
        add_pdf(cat, path)
    scan_place(cat, team, name="Team")
    ids = _files_by_name(cat)

    cat.connection.execute("UPDATE files SET doc_number = 'LZN-9010' WHERE id = %s", (ids["Spec.pdf"],))
    cat.connection.execute("UPDATE files SET doc_number = 'ABC' WHERE id = %s", (ids["Short.pdf"],))

    mentions = {(r.from_file, r.to_file): r for r in find_relations(cat) if r.kind == "mentions"}
    by_doc = mentions[(ids["Notes.pdf"], ids["Spec.pdf"])]
    by_stem = mentions[(ids["Notes.pdf"], ids["Quarter6.pdf"])]
    assert (by_doc.strength, by_doc.evidence) == (0.75, "mentions document LZN-9010")
    assert (by_stem.strength, by_stem.evidence) == (0.55, "mentions Quarter6.pdf")
    # 3-character doc_number ('ABC') and 5-character stem ('Short') do not count:
    assert (ids["Notes.pdf"], ids["Short.pdf"]) not in mentions


def test_a_verified_sub_clip_is_part_of_its_recording(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    (team / "Kick off.mp4").write_bytes(b"full-recording-bytes")
    (team / "Highlight.mp4").write_bytes(b"subclip-bytes")
    (team / "Blurry.mp4").write_bytes(b"low-quality-parent-bytes")
    scan_place(cat, team, name="Team")
    ids = _files_by_name(cat)

    def cid(name: str) -> int:
        return cat.connection.execute("SELECT content_id FROM files WHERE id = %s", (ids[name],)).fetchone()[0]

    cat.connection.execute(
        "INSERT INTO recording_subclips (child_content_id, parent_content_id, offset_s, end_s, matched_share, "
        "audio_coverage, visual_coverage, max_unmatched_s, quality_ok, extraction_verified, block_reason) "
        "VALUES (%s, %s, 65.0, 260.0, 0.974, 0.98, 0.96, 0.5, TRUE, TRUE, NULL), "
        "       (%s, %s, 10.0, 50.0, 0.99, 0.99, 0.99, 0.0, FALSE, TRUE, 'parent resolution lower')",
        (cid("Highlight.mp4"), cid("Kick off.mp4"), cid("Blurry.mp4"), cid("Kick off.mp4")),
    )

    part_of = {(r.from_file, r.to_file): r for r in find_relations(cat) if r.kind == "part_of"}
    assert list(part_of) == [(ids["Highlight.mp4"], ids["Kick off.mp4"])]
    rel = part_of[(ids["Highlight.mp4"], ids["Kick off.mp4"])]
    assert (rel.strength, rel.evidence) == (0.97, "part of Kick off.mp4, 01:05 to 04:20")


def test_files_added_in_the_app_are_never_related(cat, tmp_path):
    a = make_deck(tmp_path / "Plan Rev A.pdf", ["Launch overview"])
    b = make_deck(tmp_path / "Plan Rev B.pdf", ["Launch overview updated"])
    add_pdf(cat, a)
    add_pdf(cat, b)

    assert find_relations(cat) == []
    assert run_relations(cat, datetime(2026, 11, 13, 12, 0, tzinfo=UTC)) == RelationsReport(0, 0, 0)


def test_running_again_changes_nothing_and_a_removed_copy_loses_its_links(cat, tmp_path):
    team = tmp_path / "team"
    archive = tmp_path / "archive"
    team.mkdir()
    archive.mkdir()
    kept = make_deck(team / "Plan.pdf", ["One"])
    extra = archive / "Plan copy.pdf"
    extra.write_bytes(kept.read_bytes())

    scan_place(cat, team, name="Team")
    scan_place(cat, archive, name="Archive")
    now = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)

    assert run_relations(cat, now) == RelationsReport(added=1, updated=0, removed=0)
    assert run_relations(cat, now) == RelationsReport(added=0, updated=0, removed=0)

    extra.unlink()
    scan_place(cat, archive, name="Archive")
    dropped = run_relations(cat, now)
    assert dropped.removed == 1
    assert cat.connection.execute("SELECT count(*) FROM relations").fetchone()[0] == 0


def test_sub_documents_whole_names_copies_and_slides_drawn_alike_are_related_as_they_are(cat, tmp_path):
    team, home, archive = (tmp_path / name for name in ("team", "home", "archive"))
    for folder in (team, home, archive):
        folder.mkdir()
    pdfs = [make_deck(team / "1_155 19-FGC 101 0490-01 rev A.pdf", ["1/155 19-FGC 101 0490-01 Radio budget"]),
            make_deck(team / "1_155 19-FGC 101 0490-01 rev B.pdf", ["1/155 19-FGC 101 0490-01 Radio budget, revised"]),
            make_deck(team / "1_155 19-FGC 101 0490-02 rev A.pdf", ["1/155 19-FGC 101 0490-02 Cooling"]),
            make_deck(team / "Planning notes.pdf", ["Planning notes", "Agenda", "Actions",  # past the pages a number
                                                    "Read 1/155 19-FGC 101 0490-02, Roadmap.pdf, not Roadmapping"]),
            # is read from (storage/scan.py), so this one is mentioned, never the notes' own
            make_deck(team / "Roadmap.pdf", ["Roadmap for the radio units"]),
            make_deck(team / "Aurora intro.pdf", ["Aurora overview of the radio units", "Budget lines"]),
            make_deck(team / "Aurora review.pdf", ["Aurora overview of the radio units", "Timeline and risks"])]
    for copy in (home / "Roadmap.pdf", archive / "Roadmap.pdf"):
        copy.write_bytes((team / "Roadmap.pdf").read_bytes())
    for path in pdfs:
        add_pdf(cat, path)
    for folder, name in ((team, "Team"), (home, "Home"), (archive, "Archive")):
        scan_place(cat, folder, name=name)
    run_relations(cat, datetime(2026, 11, 13, 12, 0, tzinfo=UTC))
    found = {(kind, a, b) for kind, a, b in cat.connection.execute(
        "SELECT r.kind, pa.name || ':' || regexp_replace(fa.path, '^.*/', ''), "
        "pb.name || ':' || regexp_replace(fb.path, '^.*/', '') FROM relations r "
        "JOIN files fa ON fa.id = r.from_file JOIN places pa ON pa.id = fa.place_id "
        "JOIN files fb ON fb.id = r.to_file JOIN places pb ON pb.id = fb.place_id")}
    roadmaps = {"Team:Roadmap.pdf", "Home:Roadmap.pdf", "Archive:Roadmap.pdf"}
    assert {frozenset((a, b)) for kind, a, b in found if kind == "same_content"} == {  # every pair of copies
        frozenset((a, b)) for a in roadmaps for b in roadmaps if a != b}
    assert {(a, b) for kind, a, b in found if kind == "version_of"} == {
        ("Team:1_155 19-FGC 101 0490-01 rev B.pdf", "Team:1_155 19-FGC 101 0490-01 rev A.pdf")}
    assert {(a, b) for kind, a, b in found if kind == "mentions"} == {
        ("Team:Planning notes.pdf", "Team:1_155 19-FGC 101 0490-02 rev A.pdf"),
        *(("Team:Planning notes.pdf", roadmap) for roadmap in roadmaps)}
    assert {frozenset((a, b)) for kind, a, b in found if kind == "shares_slides"} == {
        frozenset(("Team:Aurora intro.pdf", "Team:Aurora review.pdf"))}
