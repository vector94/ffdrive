from fastapi.testclient import TestClient

from conftest import place_with
from fakes import speaking
from signing_in import signed_in
from ffdrive.storage.scan import scan_place
from ffdrive.storage.tree import place_trees
from ffdrive.web.app import create_app


def test_place_trees_sum_nested_folders_sort_largest_first_and_group_tail_files(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", notes="root note")
    projects = team / "Projects" / "Q3"
    projects.mkdir(parents=True)
    (projects / "talk.mp4").write_bytes(samples.video.read_bytes())
    (team / "Docs").mkdir()
    (team / "Docs" / "Roadmap.pdf").write_bytes(samples.pdf.read_bytes())
    for idx in range(5):
        (team / f"tiny-{idx}.txt").write_text(f"item {idx}")

    scan_place(cat, team, name="Team site", kind="shared_site")

    [built] = place_trees(cat, max_files=3)
    root = built.tree
    assert (built.name, built.kind) == ("Team site", "shared_site")
    assert [f.name for f in root.folders] == ["Projects", "Docs"]
    assert root.folders[0].folders[0].name == "Q3"
    assert root.folders[0].folders[0].path == "Projects/Q3"
    assert len(root.items) == 3 and root.smaller_files == 3 and root.smaller_bytes > 0
    assert root.bytes == (
        sum(f.bytes for f in root.folders) + sum(i.bytes for i in root.items) + root.smaller_bytes
    )
    assert root.files == (
        sum(f.files for f in root.folders) + len(root.items) + root.smaller_files
    )


def test_a_folders_own_files_come_largest_first_page_by_page_and_continue_where_the_tree_stops(db, cat, tmp_path):
    team = place_with(tmp_path / "team")
    (team / "Docs").mkdir()
    for n in range(45):  # sizes 1..45 bytes, some equal sizes to test the order between equals
        (team / f"note {n:02}.txt").write_text("x" * (1 + n // 2))
    (team / "Docs" / "big.txt").write_text("y" * 1000)  # in a subfolder: never one of the root's own files
    scan_place(cat, team, name="Team site", kind="shared_site")
    [built] = place_trees(cat)
    tree_names = [item.name for item in built.tree.items]
    assert (len(tree_names), built.tree.smaller_files) == (40, 5)

    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out", engines=speaking())
    with signed_in(TestClient(app, base_url="http://127.0.0.1")) as client:
        first = client.get("/api/tree/files", params={"place": "Team site", "limit": 40})
        rest = client.get("/api/tree/files", params={"place": "Team site", "limit": 50, "offset": 40})
        docs = client.get("/api/tree/files", params={"place": "Team site", "path": "Docs"})
        missing = client.get("/api/tree/files", params={"place": "Nowhere"})
    assert first.headers["X-Total-Count"] == rest.headers["X-Total-Count"] == "45"
    assert [f["name"] for f in first.json()] == tree_names  # the same order as the tree, so paging joins up
    rest_files = rest.json()
    assert len(rest_files) == 5 and sum(f["bytes"] for f in rest_files) == built.tree.smaller_bytes
    assert [f["bytes"] for f in first.json() + rest_files] == sorted((f["bytes"] for f in first.json() + rest_files),
                                                                     reverse=True)
    assert [(f["name"], f["path"], f["kind"]) for f in docs.json()] == [("big.txt", "Docs/big.txt", "document")]
    assert (missing.status_code, missing.json()["detail"]) == (404, "no place called 'Nowhere'")


def test_api_tree_returns_nested_folder_hierarchy_for_each_scanned_place(db, samples, tmp_path):
    team = place_with(tmp_path / "team")
    (team / "Recordings").mkdir()
    (team / "Recordings" / "Kick off.mp4").write_bytes(samples.video.read_bytes())
    (team / "Roadmap.pdf").write_bytes(samples.pdf.read_bytes())
    empty = place_with(tmp_path / "empty")

    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out", engines=speaking())
    with signed_in(TestClient(app, base_url="http://127.0.0.1")) as client:
        client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"})
        client.post("/api/scan", json={"path": str(empty), "name": "Empty share"})
        trees = {t["name"]: t for t in client.get("/api/tree").json()}

    assert set(trees) == {"Empty share", "Team site"}
    assert (trees["Empty share"]["tree"]["files"], trees["Empty share"]["tree"]["bytes"]) == (0, 0)

    team_tree = trees["Team site"]["tree"]
    assert team_tree["files"] == 2
    assert team_tree["folders"][0]["name"] == "Recordings"
    assert team_tree["folders"][0]["items"][0]["name"] == "Kick off.mp4"
    assert team_tree["items"][0]["name"] == "Roadmap.pdf"
