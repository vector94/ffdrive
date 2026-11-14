import pymupdf
from fastapi.testclient import TestClient

from conftest import place_with
from signing_in import signed_in
from ffdrive.storage.inventory import Inventory
from ffdrive.engines import Engines
from ffdrive.storage.scan import scan_place
from ffdrive.web.app import create_app


def test_a_file_is_previewed_and_downloaded_only_by_who_may_view_it_and_only_as_scanned(cat, db, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    (team / "data.bin").write_bytes(b"\x00\x01")
    scan_place(cat, team, name="Team site")
    scan_place(cat, place_with(tmp_path / "hr", samples.pdf), name="HR")  # a copy the viewer may not see
    Inventory(cat).set_place_access("Team site", ["team"])
    Inventory(cat).set_place_access("HR", ["hr"])
    ids = {row.path.name: row.id for row in Inventory(cat).files() if row.place_name == "Team site"}
    with pymupdf.open(samples.pdf) as doc:
        pages = doc.page_count
    pdf = f"/api/files/{ids['Roadmap.pdf']}"

    def app(principal: str):
        return create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "out", database_url=db,
                          engines=Engines(embeddings=None, search_index=None, answers=None),
                          principals=frozenset({principal}))

    with signed_in(TestClient(app("guest"), base_url="http://127.0.0.1")) as client:
        assert client.get(f"{pdf}/preview").status_code == 404
    with signed_in(TestClient(app("team"), base_url="http://127.0.0.1")) as client:
        preview = client.get(f"{pdf}/preview").json()
        assert (preview["pages"], preview["pictures"], preview["note"]) == (pages, min(3, pages), None)
        assert preview["text"] and preview["path"] == "Roadmap.pdf" and preview["library_link"] is None
        picture = client.get(f"{pdf}/pages/1")
        assert (picture.status_code, picture.headers["content-type"]) == (200, "image/png")
        assert client.get(f"{pdf}/pages/{preview['pictures'] + 1}").status_code == 404

        other = client.get(f"/api/files/{ids['data.bin']}/preview").json()
        assert other["note"] == "ffdrive cannot draw this kind of file: download it to open it."

        assert client.get(f"{pdf}/extractable").json() == {"extractable": True}
        saved = client.get(f"{pdf}/download")
        assert saved.content == samples.pdf.read_bytes()
        assert 'filename="Roadmap.pdf"' in saved.headers["content-disposition"]
        # an opening of this file only, never of its copy in a place the viewer may not see
        assert cat.connection.execute("SELECT file_id, source FROM file_openings").fetchall() == [
            (ids["Roadmap.pdf"], "viewer")]

        (team / "Roadmap.pdf").write_bytes(samples.pdf.read_bytes() + b"% edited\n")
        for route in ("extractable", "download"):
            changed = client.get(f"{pdf}/{route}")
            assert (changed.status_code, changed.json()["detail"]) == (
                409, "it changed since the last scan: scan its place again")


def test_old_previews_go_once_no_file_holds_their_content(cat, db, samples, tmp_path):
    from ffdrive.extraction.preview import preview_of

    team = place_with(tmp_path / "team", samples.pdf)
    data = tmp_path / "data"
    scan_place(cat, team, name="Team site")
    [row] = Inventory(cat).files()
    preview_of(cat, row, data)
    old = row.sha256
    (team / "Roadmap.pdf").write_bytes(samples.pdf.read_bytes() + b"% edited\n")
    scan_place(cat, team, name="Team site")
    [row] = Inventory(cat).files()
    preview_of(cat, row, data)  # a new preview prunes the old content's
    assert sorted(p.name for p in (data / "previews").iterdir()) == [f"{row.sha256}.json"]
    assert not list((data / "pages").glob(f"{old}-*"))
