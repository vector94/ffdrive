"""The outbox worker and the OpenSearch index: what is searchable, and who may see it."""
from conftest import place_with
from decks import make_deck
from ffdrive import embed
from ffdrive.cli import main
from ffdrive.embed import HashEmbedder, embed_pending
from ffdrive.inventory import Inventory
from ffdrive.library import delete_results
from ffdrive.outbox import drain_outbox, reindex_all
from ffdrive.pdfs import add_pdf
from ffdrive.scan import scan_place


def doc(cat, path):
    return cat.get_slide(add_pdf(cat, path)[0]).origin_source_id


def indexed(target) -> dict[str, dict]:
    """The documents in the throwaway index, by id."""
    target.client.indices.refresh(index=target.index)
    hits = target.client.search(index=target.index, body={"size": 1000, "query": {"match_all": {}}})["hits"]["hits"]
    return {hit["_id"]: hit["_source"] for hit in hits}


def access_in_index(target, cat, content_id) -> set[tuple[str, ...]]:
    """Who the index lets open each of a content's pieces; a piece missing from the index counts as nobody."""
    docs = indexed(target)
    return {tuple(docs[f"piece_{p.id}"]["allowed_principals"]) if f"piece_{p.id}" in docs else ()
            for p in cat.pieces_of(content_id)}


def in_hr(cat, tmp_path, name="Pay scales.pdf"):
    pdf = make_deck(tmp_path / name, ["Pay scales 2026", "Bonus rules"])
    scan_place(cat, place_with(tmp_path / "hr", pdf), name="hr")
    Inventory(cat).set_place_access("hr", ["hr"])
    return pdf, doc(cat, pdf)


def delete_and_rescan(cat, folder, name):
    for pdf in folder.glob("*.pdf"):
        pdf.unlink()
    scan_place(cat, folder, name=name)


def test_removing_the_open_copy_leaves_the_pieces_to_hr_only(cat, tmp_path, os_target):
    pdf = make_deck(tmp_path / "Pay scales.pdf", ["Pay scales 2026", "Bonus rules"])
    scan_place(cat, place_with(tmp_path / "open", pdf), name="open")
    scan_place(cat, place_with(tmp_path / "hr", pdf), name="hr")
    Inventory(cat).set_place_access("hr", ["hr"])
    content = doc(cat, pdf)
    drain_outbox(cat, os_target)
    assert access_in_index(os_target, cat, content) == {("*", "hr")}
    Inventory(cat).forget_place("open")
    queued = cat.connection.execute("SELECT DISTINCT op FROM outbox WHERE processed_at IS NULL").fetchall()
    assert queued == [("upsert_piece",)]  # written by the same transaction that forgot the place
    drain_outbox(cat, os_target)
    assert access_in_index(os_target, cat, content) == {("hr",)}


def test_a_deleted_original_keeps_its_permissions_and_stays_searchable(cat, tmp_path, os_target):
    _, content = in_hr(cat, tmp_path)
    delete_and_rescan(cat, tmp_path / "hr", "hr")
    drain_outbox(cat, os_target)
    assert access_in_index(os_target, cat, content) == {("hr",)}


def test_a_copy_moved_into_hr_and_then_deleted_stays_hr_only(cat, tmp_path, os_target):
    pdf = make_deck(tmp_path / "Salaries.pdf", ["Salaries 2026", "Grades"])
    scan_place(cat, place_with(tmp_path / "open", pdf), name="open")
    scan_place(cat, place_with(tmp_path / "hr", pdf), name="hr")
    Inventory(cat).set_place_access("hr", ["hr"])
    content = doc(cat, pdf)
    delete_and_rescan(cat, tmp_path / "open", "open")  # moved into HR
    delete_and_rescan(cat, tmp_path / "hr", "hr")  # then deleted
    drain_outbox(cat, os_target)
    assert access_in_index(os_target, cat, content) == {("hr",)}


def test_tightening_the_place_of_a_deleted_original_still_applies(cat, tmp_path, os_target):
    _, content = in_hr(cat, tmp_path)
    delete_and_rescan(cat, tmp_path / "hr", "hr")
    Inventory(cat).set_place_access("hr", ["hr-leads"])
    drain_outbox(cat, os_target)
    assert access_in_index(os_target, cat, content) == {("hr-leads",)}


def test_forgetting_the_only_storage_place_never_opens_the_pieces(cat, tmp_path, os_target):
    _, content = in_hr(cat, tmp_path)
    Inventory(cat).forget_place("hr")
    drain_outbox(cat, os_target)
    assert access_in_index(os_target, cat, content) == {("hr",)}


def test_a_place_locked_to_nobody_leaves_the_index(cat, tmp_path, os_target):
    _, content = in_hr(cat, tmp_path)
    drain_outbox(cat, os_target)
    Inventory(cat).set_place_access("hr", [])
    drain_outbox(cat, os_target)
    assert access_in_index(os_target, cat, content) == {()}


def test_applying_the_same_rows_twice_gives_the_same_index(cat, tmp_path, os_target):
    doc(cat, make_deck(tmp_path / "Radio.pdf", ["Radio 4490", "Power budget"]))
    drain_outbox(cat, os_target)
    first = indexed(os_target)
    cat.connection.execute("UPDATE outbox SET processed_at = NULL")
    assert drain_outbox(cat, os_target) > 0
    assert indexed(os_target) == first


def test_a_piece_without_vectors_is_indexed_without_vector_fields(cat, tmp_path, os_target):
    doc(cat, make_deck(tmp_path / "Radio.pdf", ["Radio 4490", "Power budget"]))
    drain_outbox(cat, os_target)
    assert all("text_vec" not in d and "image_vec" not in d for d in indexed(os_target).values())
    embed_pending(cat, HashEmbedder(), tmp_path / "data")
    drain_outbox(cat, os_target)
    assert all(len(d["text_vec"]) == 768 and len(d["image_vec"]) == 768 for d in indexed(os_target).values())


def test_reindex_rebuilds_from_postgres_without_the_embedder(cat, tmp_path, os_target, monkeypatch):
    content = doc(cat, make_deck(tmp_path / "Radio.pdf", ["Radio 4490", "Power budget"]))
    embed_pending(cat, HashEmbedder(), tmp_path / "data")

    def no_model():
        raise AssertionError("a rebuild must not run the embedding model")

    monkeypatch.setattr(embed, "default_embedder", no_model)
    os_target.client.delete_by_query(index=os_target.index, body={"query": {"match_all": {}}}, refresh=True)
    assert reindex_all(cat, os_target) == 2
    docs = indexed(os_target)
    assert sorted(docs) == sorted(f"piece_{p.id}" for p in cat.pieces_of(content))
    assert all(len(d["text_vec"]) == 768 for d in docs.values())


def test_deleting_a_file_from_the_library_removes_its_pieces_from_the_index(cat, tmp_path, os_target):
    content = doc(cat, make_deck(tmp_path / "Radio.pdf", ["Radio 4490", "Power budget"]))
    drain_outbox(cat, os_target)
    assert len(indexed(os_target)) == 2
    delete_results(cat, content, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    drain_outbox(cat, os_target)
    assert indexed(os_target) == {}


def test_place_access_restricts_a_place_and_its_pieces(cat, tmp_path, os_target):
    team_pdf = make_deck(tmp_path / "Team plan.pdf", ["Team plan", "Milestones"])
    scan_place(cat, place_with(tmp_path / "team", team_pdf), name="team")
    team = doc(cat, team_pdf)
    uploaded = doc(cat, make_deck(tmp_path / "Uploaded.pdf", ["Only in the app", "Second page"]))
    assert Inventory(cat).set_place_access("team", ["team"]) == 1
    Inventory(cat).set_place_access("Added in the app", ["staff"])
    drain_outbox(cat, os_target)
    assert access_in_index(os_target, cat, team) == {("team",)}
    assert access_in_index(os_target, cat, uploaded) == {("staff",)}


def test_commands_bring_the_index_up_to_date(cat, tmp_path, os_target):
    _, content = in_hr(cat, tmp_path)
    drain_outbox(cat, os_target)
    assert main(["--data", str(tmp_path / "data"), "place-access", "hr", "hr-leads", "hr"]) == 0
    assert access_in_index(os_target, cat, content) == {("hr", "hr-leads")}
