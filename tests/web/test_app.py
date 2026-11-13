import hashlib
import shutil
import threading
import time

import cv2
import pikepdf
import psycopg
import pymupdf
import pytest
from fastapi.testclient import TestClient

from conftest import place_with, unreachable
from decks import make_bloated_pdf, make_deck, make_pdf_with_meta, make_pptx
from fakes import speaking
from signing_in import signed_in
from ffdrive.core.db import connect
from ffdrive.engines import available
from ffdrive.processing.documents import add_document
from ffdrive.processing.library import page_picture
from ffdrive.core.models import Sentence
from ffdrive.core.kinds import NOT_A_DECK
from ffdrive.processing.pdfs import add_pdf, render_page
from ffdrive.processing.decks import add_pptx
from ffdrive.core.probe import sha256_of
from ffdrive.web.app import create_app


def talk(audio, progress):
    return [Sentence(15.0, 18.0, "The launch moves to the second quarter.")]


LOCAL = "http://127.0.0.1"  # the app answers only its own names, so its test client uses one


@pytest.fixture
def client(db, tmp_path):
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out", engines=speaking(talk))
    with TestClient(app, base_url=LOCAL) as c:
        yield signed_in(c)


def test_every_request_closes_its_catalogue(client, monkeypatch):
    from ffdrive.core.catalogue import Catalogue
    closed = []
    real = Catalogue.close
    monkeypatch.setattr(Catalogue, "close", lambda self: (closed.append(1), real(self))[1])
    for _ in range(3):
        client.get("/api/items")
    assert len(closed) == 3


def test_a_job_fails_politely_when_the_database_cannot_be_reached(tmp_path, samples):
    from ffdrive.web.jobs import JobQueue
    jobs = JobQueue(data_dir=tmp_path, out_dir=tmp_path / "out", engines=speaking(talk),
                    database_url="postgresql://ffdrive:x@127.0.0.1:1/ffdrive")
    jobs.add([samples.pdf])
    end = time.monotonic() + 20
    while jobs.busy() and time.monotonic() < end:
        time.sleep(0.1)
    [job] = jobs.snapshot()
    assert job["status"] == "failed" and "cannot reach the database" in job["message"] and not jobs.busy()


def test_a_database_that_cannot_be_reached_answers_503_with_the_plain_message(client, db, tmp_path, monkeypatch):
    from ffdrive.core.catalogue import Catalogue

    def refused(*args, **kwargs):
        raise psycopg.OperationalError('connection to server at "127.0.0.1", port 5433 failed: Connection refused')

    real = Catalogue.connect.__func__

    def stopped(cls, url=None):  # the database stops once the guard has let the request in: the route's own connection
        with monkeypatch.context() as patched:
            patched.setattr(psycopg, "connect", refused)
            return real(cls, url)

    monkeypatch.setattr(Catalogue, "connect", classmethod(stopped))
    assert client.get("/api/me").status_code == 200  # the guard still finds who is signed in
    replies = [client.get(url) for url in ("/api/places", "/api/savings", "/api/duplicates", "/api/items")]
    replies.append(client.post("/api/scan", json={"path": str(tmp_path), "name": "Team site"}))
    assert [(reply.status_code, reply.json()["detail"]) for reply in replies] == [(503, unreachable(db))] * 5


def test_a_connection_lost_during_a_request_answers_503_without_psycopgs_words(client, db, monkeypatch):
    from ffdrive.storage.inventory import Inventory

    def lost(self, states=("active",)):
        raise psycopg.OperationalError("consuming input failed: server closed the connection unexpectedly")

    monkeypatch.setattr(Inventory, "files", lost)
    reply = client.get("/api/places")
    assert (reply.status_code, reply.json()["detail"]) == (503, unreachable(db))


def wait(client, timeout=120):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        jobs = client.get("/api/jobs").json()
        if jobs and all(j["status"] in ("done", "failed") for j in jobs):
            return jobs
        time.sleep(0.2)
    raise AssertionError("processing did not finish")


def folder_with(tmp_path, *files):
    folder = tmp_path / "files"; (folder / "sub").mkdir(parents=True)
    for src in files:
        shutil.copyfile(src, folder / src.name)
    (folder / "sub" / "notes.csv").write_text("not a recording,nor a document\n")
    return folder


def items(client, kind):
    return [i for i in client.get("/api/items").json() if i["kind"] == kind]


def test_a_folder_is_processed_pdfs_first_and_other_files_are_listed(samples, client, tmp_path):
    reply = client.post("/api/add", json={"path": str(folder_with(tmp_path, samples.video, samples.pdf))}).json()
    assert reply == {"queued": ["Roadmap.pdf", "Kick off.mp4"], "skipped": ["notes.csv"]}
    jobs = wait(client)
    assert [(j["name"], j["status"], j["step"]) for j in jobs] == [("Roadmap.pdf", "done", "package"),
                                                                    ("Kick off.mp4", "done", "package")]
    assert jobs[1]["size_after"] < jobs[1]["size_before"]
    assert jobs[1]["fraction"] == 1.0 and jobs[1]["started"] <= jobs[1]["finished"]  # what the progress bar shows
    assert [i["name"] for i in client.get("/api/items").json()] == ["Kick off.mp4", "Roadmap.pdf"]


def test_the_document_reads_in_time_order_with_its_pictures(samples, client, tmp_path):
    client.post("/api/add", json={"path": str(folder_with(tmp_path, samples.video, samples.pdf))}); wait(client)
    doc = client.get(f"/api/items/{items(client, 'recording')[0]['id']}").json()
    slides = [s for s in doc["sections"] if s["kind"] == "slide"]
    assert [s["slide"]["source"].get("page") for s in slides] == [1, 2, 3, 4, 2, None]
    assert slides[1]["sentences"][0]["text"] == "The launch moves to the second quarter."
    for s in slides:
        picture = client.get(s["slide"]["image"])
        assert picture.status_code == 200 and picture.headers["content-type"].startswith("image/")


def test_a_pdf_reads_page_by_page(samples, client, tmp_path):
    client.post("/api/add", json={"path": str(samples.pdf)}); wait(client)
    pages = client.get(f"/api/items/{items(client, 'pdf')[0]['id']}").json()["pages"]
    assert [p["page"] for p in pages] == [1, 2, 3, 4] and client.get(pages[0]["image"]).status_code == 200


def test_a_page_picture_left_by_an_earlier_catalogue_is_never_shown(client, cat, samples, tmp_path):
    ids = add_pdf(cat, samples.pdf)
    pages = tmp_path / "data" / "pages"
    pages.mkdir(parents=True, exist_ok=True)
    (pages / f"{ids[0]}.png").write_bytes(b"an earlier catalogue's picture")  # slide ids start again in a new one
    reply = client.get(f"/api/slides/{ids[0]}/image")
    with pymupdf.open(samples.pdf) as doc:
        page_one = cv2.imencode(".png", render_page(doc[0], 960))[1].tobytes()
    assert (reply.status_code, reply.content) == (200, page_one)


def test_deleting_a_pdf_removes_its_page_pictures(client, cat, samples, tmp_path):
    ids = add_pdf(cat, samples.pdf)
    for slide_id in ids[:2]:
        assert client.get(f"/api/slides/{slide_id}/image").status_code == 200
    pages = tmp_path / "data" / "pages"
    assert len(list(pages.iterdir())) == 2
    assert client.delete(f"/api/items/{cat.get_slide(ids[0]).origin_source_id}").status_code == 200
    assert list(pages.iterdir()) == []


def test_documents_and_pictures_go_before_recordings_and_read_page_by_page(client, samples, documents, tmp_path):
    folder = folder_with(tmp_path, samples.video_no_audio, documents.files[".docx"], documents.files[".png"])
    reply = client.post("/api/add", json={"path": str(folder)}).json()
    assert reply == {"queued": ["Picture.png", "Report.docx", "no audio.mp4"], "skipped": ["notes.csv"]}
    jobs = wait(client)
    assert [(j["name"], j["kind"], j["status"], j["message"]) for j in jobs] == [
        ("Picture.png", "image", "done", "1 page"), ("Report.docx", "document", "done", "1 page"),
        ("no audio.mp4", "recording", "done", "")]
    for item in items(client, "document") + items(client, "image"):
        doc = client.get(f"/api/items/{item['id']}").json()
        assert (doc["kind"], doc["item"]["pages"], len(doc["pages"])) == (item["kind"], 1, 1)
        assert "Launch plan" in doc["pages"][0]["text"]
        picture = client.get(doc["pages"][0]["image"])
        assert (picture.status_code, picture.headers["content-type"]) == (200, "image/png")
    for name in ("Picture.ffdrive", "Report.ffdrive"):
        assert sorted(p.name for p in (tmp_path / "data" / "out" / name).iterdir()) == [
            "figures", "manifest.json", "slides", "thumbnails"]
    recording = {p.name for p in (tmp_path / "data" / "out" / "no audio.ffdrive").iterdir()}
    assert {"figures", "manifest.json", "slides", "thumbnails"} <= recording  # every package has the same folders


def test_an_office_page_is_drawn_again_when_its_picture_is_gone(client, cat, documents, tmp_path):
    ids = add_document(cat, documents.files[".odp"], data_dir=tmp_path / "data")
    shutil.rmtree(tmp_path / "data" / "pages")
    assert client.get(f"/api/slides/{ids[2]}/image").status_code == 200
    sha = sha256_of(documents.files[".odp"])
    assert all(page_picture(tmp_path / "data", sha, n).exists() for n in range(1, 5))  # one conversion, every page


def test_a_damaged_document_says_so_plainly_with_the_details_apart(client, documents):
    client.post("/api/add", json={"path": str(documents.broken[".docx"])})
    job = wait(client)[0]
    assert (job["kind"], job["status"]) == ("document", "failed")
    assert job["message"] == "this file could not be read: it may be damaged or password-protected"
    assert job["detail"] == "LibreOffice cannot open it: it may be damaged or password-protected"


def test_an_uploaded_document_is_processed(client, documents, tmp_path):
    with documents.files[".epub"].open("rb") as f:
        reply = client.post("/api/upload", files=[("files", ("Report.epub", f, "application/epub+zip"))]).json()
    assert reply["queued"] == ["Report.epub"] and wait(client)[0]["status"] == "done"
    [item] = items(client, "document")
    assert (item["name"], item["pages"]) == ("Report.epub", 1)


def test_an_uploaded_file_is_processed_and_kept_in_the_data_folder(samples, client, tmp_path):
    with samples.video.open("rb") as f:
        reply = client.post("/api/upload", files=[("files", ("Kick off.mp4", f, "video/mp4"))]).json()
    assert reply["queued"] == ["Kick off.mp4"] and wait(client)[0]["status"] == "done"
    assert (tmp_path / "data" / "uploads" / "Kick off.mp4").exists()


def test_deleting_removes_the_results_but_never_the_files(samples, client, tmp_path):
    folder = folder_with(tmp_path, samples.video, samples.pdf)
    client.post("/api/add", json={"path": str(folder)}); wait(client)
    pdf, rec = items(client, "pdf")[0], items(client, "recording")[0]
    refused = client.delete(f"/api/items/{pdf['id']}")
    assert refused.status_code == 409 and "Kick off.mp4" in refused.json()["detail"]
    assert refused.json()["detail"].endswith("delete them first")  # what to do about it
    assert client.delete(f"/api/items/{rec['id']}").status_code == 200
    assert client.delete(f"/api/items/{pdf['id']}").status_code == 200
    assert client.get("/api/items").json() == []
    assert (folder / "Kick off.mp4").exists() and (folder / "Roadmap.pdf").exists()


def test_a_file_that_cannot_be_read_says_so_plainly_with_the_details_apart(samples, client):
    client.post("/api/add", json={"path": str(samples.broken)})
    job = wait(client)[0]
    assert job["status"] == "failed"
    assert job["message"] == "this file could not be read as a recording: it may be damaged, or still being copied"
    assert job["detail"] and str(samples.broken) not in job["message"]  # the reader's own words, kept apart


def test_a_job_that_loses_the_database_says_how_to_start_it(client, db, samples, monkeypatch):
    def lost(*args, **kwargs):
        raise psycopg.OperationalError('connection to server at "127.0.0.1", port 5433 failed: server closed it')
    monkeypatch.setattr("ffdrive.web.jobs.process_recording", lost)
    client.post("/api/add", json={"path": str(samples.video)})
    job = wait(client)[0]
    assert (job["status"], job["message"]) == ("failed", unreachable(db))
    assert "server closed it" not in job["detail"]  # never the driver's own words, which can hold connection details


def test_an_unexpected_failure_is_said_plainly_with_the_details_apart(client, samples, monkeypatch):
    monkeypatch.setattr("ffdrive.web.jobs.process_recording", lambda *a, **kw: 1 / 0)
    client.post("/api/add", json={"path": str(samples.video)})
    job = wait(client)[0]
    assert job["message"] == "processing stopped because of an unexpected problem"
    assert job["detail"] == "ZeroDivisionError: division by zero"


def test_places_say_which_folder_they_are(client, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    scanned = client.post("/api/scan", json={"path": str(team), "name": "Team site"}).json()
    assert scanned["root"] == str(team.resolve())
    assert [place["root"] for place in client.get("/api/places").json()] == [str(team.resolve())]


def test_a_path_that_does_not_exist_is_refused(client, tmp_path):
    assert client.post("/api/add", json={"path": str(tmp_path / "nowhere")}).status_code == 400


def test_thumbnails_come_only_from_their_own_folder(client, tmp_path):
    (tmp_path / "data" / "thumbnails").mkdir(parents=True)
    (tmp_path / "data" / "secret.txt").write_text("not a thumbnail")  # a file that exists, beside the folder
    reply = client.get("/api/thumbnails/..%2Fsecret.txt")
    assert reply.status_code == 404 and "not a thumbnail" not in reply.text


@pytest.mark.parametrize("host, status", [("evil.example", 400), ("127.0.0.1:8000", 200), ("localhost:8000", 200)])
def test_only_this_laptops_own_names_are_answered(client, host, status):  # so a web page cannot rebind its name to it
    assert client.get("/api/places", headers={"host": host}).status_code == status


def test_scan_then_savings_and_duplicates(client, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf); home = place_with(tmp_path / "home", samples.pdf_copy)
    assert client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"}).json()["files"] == 1
    client.post("/api/scan", json={"path": str(home), "name": "Personal drive", "kind": "personal_drive"})
    [group] = client.get("/api/duplicates").json()
    assert group["keep"]["place_name"] == "Team site"
    assert client.get("/api/savings").json()["by_cause"]["duplicates"] == samples.pdf.stat().st_size


def test_scan_errors(client, tmp_path):
    missing = client.post("/api/scan", json={"path": str(tmp_path / "gone"), "name": "Team site"})
    assert missing.status_code == 400 and missing.json()["detail"] == f"no such folder: {tmp_path / 'gone'}"
    locked = place_with(tmp_path / "locked", notes="minutes")
    locked.chmod(0)
    try:
        unopened = client.post("/api/scan", json={"path": str(locked), "name": "Locked"})
    finally:
        locked.chmod(0o700)
    assert unopened.status_code == 400
    assert unopened.json()["detail"] == f"cannot open: {locked.resolve()}: Permission denied"
    team = place_with(tmp_path / "team", notes="minutes")
    (team / "sub").mkdir()
    assert client.post("/api/scan", json={"path": str(team), "name": "Team site"}).status_code == 200  # none left locked
    inside = client.post("/api/scan", json={"path": str(team / "sub"), "name": "Sub"})
    assert inside.status_code == 409 and "inside the place 'Team site'" in inside.json()["detail"]


@pytest.mark.parametrize("folder, name, status", [("team/sub", "Sub", 409), ("other", "Team site", 409),
                                                   ("other", "Added in the app", 409), ("gone", "Gone", 400)])
def test_the_command_line_and_the_app_give_the_same_message_for_a_refused_scan(client, tmp_path, capsys, folder,
                                                                                name, status):
    from ffdrive.cli import main
    (place_with(tmp_path / "team", notes="minutes") / "sub").mkdir()
    place_with(tmp_path / "other", notes="minutes")
    data = ["--data", str(tmp_path / "data")]
    assert main([*data, "scan", str(tmp_path / "team"), "--name", "Team site"]) == 0
    capsys.readouterr()
    assert main([*data, "scan", str(tmp_path / folder), "--name", name]) == 2
    reply = client.post("/api/scan", json={"path": str(tmp_path / folder), "name": name})
    assert (reply.status_code, reply.json()["detail"]) == (status, capsys.readouterr().err.strip())


def test_a_scan_never_passes_an_unexpected_error_off_as_a_refusal(client, tmp_path, monkeypatch):
    def fail(path):
        raise UnicodeEncodeError("utf-8", "\udc80", 0, 1, "surrogates not allowed")  # a bug, not a refusal

    monkeypatch.setattr("ffdrive.storage.scan.sha256_of", fail)
    team = place_with(tmp_path / "team", notes="minutes")
    with pytest.raises(UnicodeEncodeError):  # the test client raises what the app answers 500 with
        client.post("/api/scan", json={"path": str(team), "name": "Team site"})


def test_scan_refuses_a_name_used_for_another_folder_and_the_apps_own_name(client, tmp_path):
    first, other = place_with(tmp_path / "a", notes="minutes"), place_with(tmp_path / "b", notes="minutes")
    assert client.post("/api/scan", json={"path": str(first), "name": "Team"}).status_code == 200
    taken = client.post("/api/scan", json={"path": str(other), "name": "Team"})
    assert taken.status_code == 409
    assert taken.json()["detail"] == f"a place called 'Team' already scans {first.resolve()}"
    own = client.post("/api/scan", json={"path": str(other), "name": "Added in the app"})
    assert own.status_code == 409
    assert own.json()["detail"] == "'Added in the app' is the app's own place; choose another name"


def test_scan_waits_until_processing_has_finished(client, tmp_path, monkeypatch):
    from ffdrive.web.jobs import JobQueue
    monkeypatch.setattr(JobQueue, "busy", lambda self: True)  # as while a file is being processed
    team = place_with(tmp_path / "team", notes="minutes")
    refused = client.post("/api/scan", json={"path": str(team), "name": "Team site"})
    assert refused.status_code == 409 and refused.json()["detail"] == "wait until processing has finished"
    assert client.get("/api/places").json() == []


def test_scan_refuses_a_blank_folder_or_name_and_the_kind_app(client, tmp_path):
    team = place_with(tmp_path / "team", notes="minutes")
    no_name = client.post("/api/scan", json={"path": str(team), "name": "  "})
    assert no_name.status_code == 400 and no_name.json()["detail"] == "give the place a name"
    no_folder = client.post("/api/scan", json={"path": " ", "name": "Team site"})  # never the app's own folder
    assert no_folder.status_code == 400 and no_folder.json()["detail"] == "give the folder to scan"
    assert client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "app"}).status_code == 422
    assert client.get("/api/places").json() == []


def test_a_scan_without_a_kind_keeps_the_kind_of_a_known_place(client, tmp_path):
    team = str(place_with(tmp_path / "team", notes="minutes"))

    def kind():
        [place] = client.get("/api/places").json()
        return place["kind"]

    assert client.post("/api/scan", json={"path": team, "name": "Team site"}).status_code == 200
    assert kind() == "folder"
    client.post("/api/scan", json={"path": team, "name": "Team site", "kind": "shared_site"})
    assert kind() == "shared_site"
    assert client.post("/api/scan", json={"path": team, "name": "Team site"}).status_code == 200  # kind left out
    assert kind() == "shared_site"
    assert client.post("/api/scan", json={"path": team, "name": "Team site", "kind": None}).status_code == 200
    assert kind() == "shared_site"


def test_a_scan_replies_with_its_report(client, samples, locked_pdf, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf, locked_pdf, notes="minutes")
    (team / "empty.txt").touch()
    (team / "HR").mkdir()
    (team / "HR").chmod(0)
    try:
        reply = client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"}).json()
    finally:
        (team / "HR").chmod(0o700)
    pdf, locked = samples.pdf.stat().st_size, locked_pdf.stat().st_size
    assert reply == {"place_id": reply["place_id"], "place_name": "Team site", "root": str(team.resolve()),
                     "files": 4, "new": 4, "changed": 0,
                     "removed": 0, "empty": 1, "unreadable": 1, "total_bytes": pdf + locked + 7,
                     "by_kind": {"pdf": {"files": 2, "bytes": pdf + locked}, "document": {"files": 2, "bytes": 7}},
                     "unopened_folders": [{"path": str((team / "HR").resolve()), "reason": "Permission denied"}]}


def test_places_give_each_place_its_totals_and_its_flagged_files_by_name(client, samples, locked_pdf, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf, locked_pdf, notes="minutes")
    (team / "untitled.txt").touch()
    home = place_with(tmp_path / "home", samples.pdf_copy)
    scanned = client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"}).json()
    client.post("/api/scan", json={"path": str(home), "name": "Personal drive"})
    pdf, locked = samples.pdf.stat().st_size, locked_pdf.stat().st_size
    places = client.get("/api/places").json()
    assert places == [
        {"name": "Personal drive", "root": str(home.resolve()), "kind": "folder", "files": 1, "bytes": pdf,
         "by_kind": {"pdf": {"files": 1, "bytes": pdf}}, "empty": 0, "unreadable": 0, "flagged": []},
        {"name": "Team site", "root": str(team.resolve()), "kind": "shared_site", "files": 4,
         "bytes": pdf + locked + 7,
         "by_kind": {"pdf": {"files": 2, "bytes": pdf + locked}, "document": {"files": 2, "bytes": 7}},
         "empty": 1, "unreadable": 1, "flagged": [  # by path, each with why (8.8)
             {"path": str((team / "Locked roadmap.pdf").resolve()), "state": "unreadable",
              "note": "password-protected"},
             {"path": str((team / "untitled.txt").resolve()), "state": "empty", "note": None}]}]
    assert (places[1]["files"], places[1]["bytes"], places[1]["by_kind"]) == (
        scanned["files"], scanned["total_bytes"], scanned["by_kind"])  # the same numbers as the scan report


def test_places_list_a_scanned_place_with_no_files_but_never_the_apps(client, cat, tmp_path):
    cat.add_source("pdf", tmp_path / "added.pdf", 10, "ab" * 32)  # a file added in the app: not storage
    empty = place_with(tmp_path / "empty")  # only .DS_Store, which a scan leaves out
    assert client.post("/api/scan", json={"path": str(empty), "name": "Empty share"}).json()["files"] == 0
    assert client.get("/api/places").json() == [{"name": "Empty share", "root": str(empty.resolve()),
                                                 "kind": "folder", "files": 0, "bytes": 0, "by_kind": {}, "empty": 0,
                                                 "unreadable": 0, "flagged": []}]


def test_forgetting_a_place_forgets_its_files_but_never_touches_them(client, tmp_path):
    team, home = place_with(tmp_path / "team", notes="minutes"), place_with(tmp_path / "home", notes="minutes")
    client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"})
    client.post("/api/scan", json={"path": str(home), "name": "Personal drive", "kind": "personal_drive"})
    assert len(client.get("/api/duplicates").json()) == 1
    reply = client.delete("/api/places/Personal drive")
    assert (reply.status_code, reply.json()) == (200, {"forgotten": "Personal drive", "files": 1})
    assert [place["name"] for place in client.get("/api/places").json()] == ["Team site"]
    assert client.get("/api/duplicates").json() == []
    savings = client.get("/api/savings?files=1").json()
    assert ([f["place_name"] for f in savings["files"]], savings["by_cause"]["duplicates"]) == (["Team site"], 0)
    assert (home / "notes.txt").read_text() == "minutes" and (team / "notes.txt").read_text() == "minutes"
    assert client.post("/api/scan", json={"path": str(home), "name": "Home"}).status_code == 200  # free again


def test_forgetting_needs_a_known_place_and_no_scan_or_processing_running(client, db, tmp_path, monkeypatch):
    from ffdrive.web.jobs import JobQueue
    unknown = client.delete("/api/places/Nowhere")
    assert (unknown.status_code, unknown.json()["detail"]) == (404, "no place called 'Nowhere'")
    client.post("/api/scan", json={"path": str(place_with(tmp_path / "team", notes="minutes")), "name": "Team site"})
    with connect(db) as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(hashtext('ffdrive-scan'))")  # a scan in another process
        scanning = client.delete("/api/places/Team site")
    assert (scanning.status_code, scanning.json()["detail"]) == (409, "a scan is already running")
    monkeypatch.setattr(JobQueue, "busy", lambda self: True)  # as while a file is being processed
    processing = client.delete("/api/places/Team site")
    assert (processing.status_code, processing.json()["detail"]) == (409, "wait until processing has finished")
    assert [place["name"] for place in client.get("/api/places").json()] == ["Team site"]


def test_a_place_forgotten_while_the_places_are_read_is_left_out(client, db, tmp_path, monkeypatch):
    from ffdrive.core.catalogue import Catalogue
    from ffdrive.storage.inventory import Inventory
    client.post("/api/scan", json={"path": str(place_with(tmp_path / "team", notes="minutes")), "name": "Team site"})
    real_places = Inventory.places

    def places_read_after_a_forget(self):  # another request forgets the place after this one read its files
        other = Catalogue.connect(db)
        try:
            Inventory(other).forget_place("Team site")
        finally:
            other.close()
        return real_places(self)

    monkeypatch.setattr(Inventory, "places", places_read_after_a_forget)
    assert client.get("/api/places").json() == []


def test_duplicates_give_each_copy_with_its_place_and_path_the_kept_one_first(client, samples, tmp_path):
    assert client.get("/api/duplicates").json() == []
    for folder, name, kind, pdf in (("home", "Personal drive", "personal_drive", samples.pdf_copy),
                                    ("old", "Old files", "folder", samples.pdf),
                                    ("team", "Team site", "shared_site", samples.pdf)):
        client.post("/api/scan", json={"path": str(place_with(tmp_path / folder, pdf)), "name": name, "kind": kind})
    size = samples.pdf.stat().st_size
    kept = {"place_name": "Team site", "place_kind": "shared_site",
            "path": str((tmp_path / "team/Roadmap.pdf").resolve())}
    [group] = client.get("/api/duplicates").json()
    assert group == {
        "content_id": group["content_id"], "sha256": hashlib.sha256(samples.pdf.read_bytes()).hexdigest(),
        "size_bytes": size, "extra_bytes": 2 * size, "keep": kept,
        "copies": [kept | {"keep": True},
                   {"place_name": "Old files", "place_kind": "folder",
                    "path": str((tmp_path / "old/Roadmap.pdf").resolve()), "keep": False},
                   {"place_name": "Personal drive", "place_kind": "personal_drive",
                    "path": str((tmp_path / "home/Roadmap (1).pdf").resolve()), "keep": False}],
        "match": "same bytes", "differs_in": []}


def test_a_copy_saved_again_with_new_dates_is_a_duplicate_that_says_what_differs(client, samples, tmp_path):
    saved_again = tmp_path / "Roadmap saved again.pdf"
    with pikepdf.open(samples.pdf) as pdf:
        pdf.docinfo["/ModDate"] = "D:20261112120000"
        pdf.docinfo["/Producer"] = "pikepdf"
        pdf.save(saved_again)
    for folder, name, kind, pdf in (("team", "Team site", "shared_site", samples.pdf),
                                    ("home", "Personal drive", "personal_drive", saved_again)):
        client.post("/api/scan", json={"path": str(place_with(tmp_path / folder, pdf)), "name": name, "kind": kind})
    [group] = client.get("/api/duplicates").json()
    assert (group["match"], group["differs_in"]) == ("same content", ["ModDate", "Producer"])
    assert [c["path"] for c in group["copies"]] == [str((tmp_path / "team/Roadmap.pdf").resolve()),
                                                     str((tmp_path / "home/Roadmap saved again.pdf").resolve())]
    assert group["extra_bytes"] == saved_again.stat().st_size != samples.pdf.stat().st_size


def test_savings_leave_out_the_files_unless_asked(client, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf); home = place_with(tmp_path / "home", samples.pdf_copy)
    client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"})
    client.post("/api/scan", json={"path": str(home), "name": "Personal drive", "kind": "personal_drive"})
    report = client.get("/api/savings").json()
    assert "files" not in report
    assert set(report) == {
        "before_bytes", "after_bytes", "saved_bytes", "saved_share", "by_cause", "own_data_bytes",
        "bin_bytes", "cleaned_in_bin_freed_bytes", "purged_bytes", "scenarios", "compute",
        "freed_bytes", "would_free_bytes", "would_free_estimated", "open_proposals",
    }
    size = samples.pdf.stat().st_size
    assert (report["freed_bytes"], report["would_free_bytes"], report["would_free_estimated"],
            report["open_proposals"]) == (0, size, False, 1)  # the copy is proposed, not yet removed
    assert client.get("/api/savings?files=1").json()["files"] == [
        {"path": str((home / "Roadmap (1).pdf").resolve()), "place_name": "Personal drive", "before_bytes": size,
         "after_bytes": 0, "cause": "duplicate"},
        {"path": str((team / "Roadmap.pdf").resolve()), "place_name": "Team site", "before_bytes": size,
         "after_bytes": size, "cause": "kept"}]


def test_savings_count_only_the_own_data_that_serves_the_scanned_places(client, samples, tmp_path):
    assert client.get("/api/savings").json()["own_data_bytes"] == 0  # nothing scanned yet
    client.post("/api/scan", json={"path": str(place_with(tmp_path / "team", samples.pdf)), "name": "Team site"})
    scanned = client.get("/api/savings").json()["own_data_bytes"]
    assert scanned > 0  # the tables, counted whole
    (tmp_path / "data" / "slides").mkdir(parents=True)
    (tmp_path / "data" / "slides" / "1.png").write_bytes(bytes(1000))  # a picture nothing scanned uses
    assert client.get("/api/savings").json()["own_data_bytes"] == scanned


def test_a_scan_takes_a_path_in_the_home_folder(client, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    place_with(tmp_path / "team", notes="minutes")
    assert client.post("/api/scan", json={"path": "~/team", "name": "Team site"}).json()["files"] == 1


def test_a_path_in_an_unknown_users_home_folder_is_refused(client):
    scan = client.post("/api/scan", json={"path": "~nosuchuser/team", "name": "Team site"})
    assert scan.status_code == 400 and scan.json()["detail"] == "no such folder: ~nosuchuser/team"
    add = client.post("/api/add", json={"path": "~nosuchuser/x.pdf"})
    assert add.status_code == 400 and add.json()["detail"] == "no such file or folder: ~nosuchuser/x.pdf"
    for url in ("/api/scan", "/api/add"):  # a user name that cannot even be looked up
        assert client.post(url, json={"path": "~no\x00user/team", "name": "Team site"}).status_code == 400


def test_only_one_scan_runs_at_a_time(client, tmp_path, monkeypatch):
    from ffdrive.storage import scan
    team, home = place_with(tmp_path / "team", notes="minutes"), place_with(tmp_path / "home", notes="list")
    second = {}  # the second scan, asked for while the first one runs
    real_walk = scan._walk

    def ask_for_a_second_scan():
        second["reply"] = client.post("/api/scan", json={"path": str(home), "name": "Home"})

    def walk_while_a_second_scan_is_asked_for(root, unopened):  # inside the first scan's transaction
        if not second:  # only the first scan asks; a second one let through must not ask again
            second["asked"] = True
            asking = threading.Thread(target=ask_for_a_second_scan, daemon=True)
            asking.start()
            asking.join(5)  # a second scan that waited for the first one to end would still be waiting
            second["answered"] = not asking.is_alive()
        yield from real_walk(root, unopened)

    monkeypatch.setattr(scan, "_walk", walk_while_a_second_scan_is_asked_for)
    assert client.post("/api/scan", json={"path": str(team), "name": "Team site"}).status_code == 200
    assert second["answered"], "the second scan waited for the first one to end"
    assert second["reply"].status_code == 409 and second["reply"].json()["detail"] == "a scan is already running"
    assert client.post("/api/scan", json={"path": str(home), "name": "Home"}).status_code == 200  # free again


def test_a_scan_in_another_process_refuses_the_command_line_and_the_app(client, db, tmp_path, capsys):
    from ffdrive.cli import main
    team = place_with(tmp_path / "team", notes="minutes")
    with connect(db) as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(hashtext('ffdrive-scan'))")  # such as a scan in a terminal
        code = main(["--data", str(tmp_path / "data"), "scan", str(team), "--name", "Team site"])
        reply = client.post("/api/scan", json={"path": str(team), "name": "Team site"})
    assert (code, capsys.readouterr().err) == (2, "a scan is already running\n")
    assert (reply.status_code, reply.json()["detail"]) == (409, "a scan is already running")
    assert client.get("/api/places").json() == []


OWN_PAGE = {"X-Ffdrive": "1"}  # what ffdrive's own page sends with every request (ui/src/api/client.ts)
NOT_ITS_PAGE = (403, {"detail": "this request must come from ffdrive's own page"})


def test_other_websites_cannot_make_the_app_act(client):  # a page elsewhere can post a form to 127.0.0.1 unasked
    upload = client.post("/api/upload", files={"files": ("talk.mp4", b"not a talk")},
                         headers={"Origin": "https://evil.example"})
    assert (upload.status_code, upload.json()) == NOT_ITS_PAGE
    assert client.post("/api/scan", json={"path": "/", "name": "All"}, headers={"Origin": "null"}).status_code == 403
    elsewhere = client.post("/api/add", json={"path": "/nowhere"},
                            headers={"Origin": "https://evil.example", **OWN_PAGE})
    assert elsewhere.status_code == 403  # refused even with the header, which a browser never lets such a page add
    own_page = client.post("/api/add", json={"path": "/nowhere"},
                           headers={"Origin": "http://127.0.0.1:8000", **OWN_PAGE})
    assert own_page.status_code == 400  # ffdrive's own page gets through, to the usual answer
    assert client.post("/api/add", json={"path": "/nowhere"}).status_code == 400  # and so does the command line


def test_a_page_on_another_port_of_this_laptop_cannot_act_as_the_signed_in_admin(client):
    files = {"files": ("notes.csv", b"planted by a page on another port", "text/csv")}
    for reply in (client.post("/api/upload", files=files, headers={"Origin": "http://127.0.0.1:3000"}),
                  client.post("/api/cleanup/propose", headers={"Origin": "http://127.0.0.1:5173"}),
                  client.options("/api/items", headers={"Origin": "http://127.0.0.1:5173"})):
        assert (reply.status_code, reply.json()) == NOT_ITS_PAGE
    assert client.post("/api/upload", files=files, headers={"Origin": "http://127.0.0.1:3000", **OWN_PAGE}
                       ).status_code == 200  # ffdrive's own page, as the Vite dev server serves it on its own port
    assert client.post("/api/cleanup/propose",
                       headers={"Origin": "http://localhost:5173", **OWN_PAGE}).status_code == 200
    assert client.post("/api/cleanup/propose").status_code == 200  # no Origin: not a page, such as the command line
    assert client.get("/api/items", headers={"Origin": "http://127.0.0.1:3000"}).status_code == 200  # reading


DECK = [("Radio 4490", ["Baseband uses chip X9"], "Check thermal margin"), ("Thermal budget", ["Fan speed 40%"], "")]


def test_a_deck_is_added_listed_and_read_slide_by_slide(client, tmp_path, no_libreoffice):
    deck = make_pptx(tmp_path / "Radio review.pptx", DECK)
    assert client.post("/api/add", json={"path": str(deck)}).json() == {"queued": ["Radio review.pptx"], "skipped": []}
    [job] = wait(client)
    assert (job["kind"], job["status"], job["step"], job["message"]) == ("pptx", "done", "slides", "2 slides")
    [item] = items(client, "pptx")
    assert (item["name"], item["pages"], item["places"]) == ("Radio review.pptx", 2, ["Added in the app"])
    document = client.get(f"/api/items/{item['id']}").json()
    assert document["kind"] == "pptx" and [p["notes"] for p in document["pages"]] == ["Check thermal margin", ""]
    picture = client.get(document["pages"][0]["image"])
    assert (picture.status_code, picture.headers["content-type"]) == (200, "image/webp")


def test_decks_and_pdfs_are_processed_before_recordings(samples, client, tmp_path, no_libreoffice):
    folder = folder_with(tmp_path, samples.video, samples.pdf)
    make_pptx(folder / "Radio.pptx", DECK)
    reply = client.post("/api/add", json={"path": str(folder)}).json()
    assert reply["queued"][-1] == "Kick off.mp4" and sorted(reply["queued"][:2]) == ["Radio.pptx", "Roadmap.pdf"]
    assert all(job["status"] == "done" for job in wait(client))  # and nothing still runs into the next test


def test_a_deck_can_be_uploaded(client, tmp_path, no_libreoffice):
    deck = make_pptx(tmp_path / "Radio.pptx", DECK)
    with deck.open("rb") as f:
        reply = client.post("/api/upload", files=[("files", ("Radio.pptx", f, "application/octet-stream"))]).json()
    assert reply["queued"] == ["Radio.pptx"] and wait(client)[0]["status"] == "done"


def test_a_deck_that_cannot_be_read_says_so_plainly_with_the_details_apart(client, tmp_path):
    bad = tmp_path / "broken.pptx"
    bad.write_bytes(b"not a deck")
    client.post("/api/add", json={"path": str(bad)})
    [job] = wait(client)
    assert (job["status"], job["detail"]) == ("failed", NOT_A_DECK)
    assert job["message"] == ("this PowerPoint file could not be read: it may be damaged, password-protected or "
                              "saved in an older format")


def test_a_deck_whose_slides_a_recording_shows_cannot_be_deleted_and_says_slides(client, cat, tmp_path,
                                                                                no_libreoffice):
    from ffdrive.core.models import ScreenKind, SlideSpan
    ids = add_pptx(cat, make_pptx(tmp_path / "Radio.pptx", DECK), data_dir=tmp_path / "data")
    talk = cat.add_source("recording", tmp_path / "talk.mp4", 1000, "0" * 64)
    cat.add_span(talk, SlideSpan(ids[0], ScreenKind.SLIDE, 0.0, 5.0))
    refused = client.delete(f"/api/items/{cat.get_slide(ids[0]).origin_source_id}")
    assert (refused.status_code, refused.json()["detail"]) == (
        409, "recordings still show its slides: talk.mp4; delete them first")


def test_deleting_a_deck_removes_its_slide_pictures_but_never_the_deck(client, cat, tmp_path, no_libreoffice):
    deck = make_pptx(tmp_path / "Radio.pptx", DECK)
    ids = add_pptx(cat, deck, data_dir=tmp_path / "data")
    pictures = [cat.get_slide(slide_id).image_path for slide_id in ids]
    assert all(picture.exists() for picture in pictures)
    assert client.delete(f"/api/items/{cat.get_slide(ids[0]).origin_source_id}").status_code == 200
    assert not any(picture.exists() for picture in pictures) and deck.exists()


def test_a_bloated_pdf_gets_a_smaller_copy_shown_with_its_sizes(client, tmp_path):
    pdf = make_bloated_pdf(tmp_path / "Bloated.pdf")
    client.post("/api/add", json={"path": str(pdf)})
    [job] = wait(client)
    assert (job["status"], job["step"], job["message"]) == ("done", "package", "6 pages")
    assert job["size_before"] == pdf.stat().st_size and job["size_after"] < job["size_before"] / 10
    [item] = items(client, "pdf")
    assert item["size_after"] == job["size_after"]
    assert client.get(f"/api/items/{item['id']}").json()["item"]["size_after"] == job["size_after"]


def test_a_pdf_that_would_not_get_smaller_is_kept_as_it_is(client, tmp_path):
    client.post("/api/add", json={"path": str(make_pdf_with_meta(tmp_path / "Tiny.pdf"))})
    [job] = wait(client)
    assert (job["status"], job["message"], job["size_after"]) == ("done", "1 page, kept as it is", None)
    assert items(client, "pdf")[0]["size_after"] is None


# --- the viewer's upgrades: sound, related files, versions compared ----------------------------------------------------

def test_a_recording_asked_for_at_level_b_lists_its_level_and_streams_its_sound(samples, client):
    client.post("/api/add", json={"path": str(samples.video), "level": "B"})
    wait(client)
    [item] = items(client, "recording")
    assert (item["package_level"], item["has_audio"], item["motion_warning"]) == ("B", True, False)
    sound = client.get(f"/api/items/{item['id']}/audio")
    assert (sound.status_code, sound.headers["content-type"]) == (200, "audio/ogg") and sound.content


def test_a_level_a_recording_has_no_sound_to_stream(samples, client):
    client.post("/api/add", json={"path": str(samples.video)})
    wait(client)
    [item] = items(client, "recording")
    assert (item["package_level"], item["has_audio"]) == ("A", False)
    refused = client.get(f"/api/items/{item['id']}/audio")
    assert (refused.status_code, refused.json()["detail"]) == (404, "this recording's smaller version keeps no sound")


def test_an_upload_can_ask_for_the_speech_as_sound(samples, client):
    with samples.video.open("rb") as f:
        client.post("/api/upload", files=[("files", ("Kick off.mp4", f, "video/mp4"))], data={"level": "B"})
    wait(client)
    assert items(client, "recording")[0]["has_audio"] is True


REV_B = ["Title: Radio 4490", "Baseband: Radio 4490 uses chip X9 at 120W", "Legacy appendix"]
REV_C = ["Title: Radio 4490", "New thermal overview slide", "Baseband: Radio 4490 uses chip X10 at 115W"]


def two_revisions(client, tmp_path):
    folder = tmp_path / "decks"
    folder.mkdir()
    make_deck(folder / "Architecture Rev B.pdf", REV_B)
    make_deck(folder / "Architecture Rev C.pdf", REV_C)
    client.post("/api/add", json={"path": str(folder)})
    wait(client)
    by_name = {item["name"]: item["id"] for item in items(client, "pdf")}
    return by_name["Architecture Rev B.pdf"], by_name["Architecture Rev C.pdf"]


def test_related_lists_the_other_versions_that_can_be_opened(client, tmp_path):
    rev_b, rev_c = two_revisions(client, tmp_path)
    related = client.get(f"/api/items/{rev_b}/related").json()
    [newer] = related["newer_versions"]
    assert (newer["content_id"], newer["name"], newer["revision"], newer["in_library"]) == (
        rev_c, "Architecture Rev C.pdf", "C", True)
    assert related["older_versions"] == [] and related["copies"] == [] and related["recordings_showing"] == []


def test_two_versions_compare_slide_by_slide_with_the_older_on_the_left(client, tmp_path):
    rev_b, rev_c = two_revisions(client, tmp_path)
    for first, second in ((rev_c, rev_b), (rev_b, rev_c)):  # whichever is open, the older one is on the left
        diff = client.get(f"/api/items/{first}/diff/{second}").json()
        assert (diff["older"]["id"], diff["newer"]["id"], diff["newer"]["revision"]) == (rev_b, rev_c, "C")
    assert diff["counts"] == {"unchanged": 1, "changed": 1, "added": 1, "removed": 1}
    assert [s["change"] for s in diff["slides"]] == ["unchanged", "added", "changed", "removed"]
    changed = diff["slides"][2]
    assert (changed["older"]["page"], changed["newer"]["page"]) == (2, 3)
    assert changed["newer"]["image"] == f"/api/slides/{changed['newer']['slide_id']}/image"
    assert {"op": "removed", "word": "X9", "number": True} in changed["words"]
    assert {"op": "added", "word": "X10", "number": True} in changed["words"]
    assert diff["slides"][1]["older"] is None and diff["slides"][3]["newer"] is None


def test_comparing_needs_two_different_documents_in_the_library(client, samples, tmp_path):
    rev_b, _ = two_revisions(client, tmp_path)
    client.post("/api/add", json={"path": str(samples.video)})
    wait(client)
    talk = items(client, "recording")[0]["id"]
    same = client.get(f"/api/items/{rev_b}/diff/{rev_b}")
    assert (same.status_code, same.json()["detail"]) == (400, "choose another version to compare with")
    recording = client.get(f"/api/items/{rev_b}/diff/{talk}")
    assert (recording.status_code, recording.json()["detail"]) == (400, "only PDFs and PowerPoint decks can be compared")
    assert client.get(f"/api/items/{rev_b}/diff/99999").status_code == 404


def test_a_documents_item_says_its_revision_and_where_its_date_came_from(client, tmp_path):
    pdf = make_pdf_with_meta(tmp_path / "Roadmap rev B.pdf", mod_date="D:20260315100000Z")
    client.post("/api/add", json={"path": str(pdf)})
    wait(client)
    [item] = items(client, "pdf")
    assert (item["revision"], item["doc_date"], item["date_source"]) == ("B", "2026-03-15T10:00:00Z", "metadata")


def test_an_upload_keeps_the_files_own_modified_time(client, tmp_path):
    pdf = make_pdf_with_meta(tmp_path / "Notes.pdf")  # no date inside it, none in its name
    with pdf.open("rb") as f:
        client.post("/api/upload", files=[("files", ("Notes.pdf", f, "application/pdf"))],
                    data={"modified": "1767225600000"})  # 2026-01-01 00:00 UTC, in milliseconds, as browsers give it
    wait(client)
    [item] = items(client, "pdf")
    assert (item["doc_date"], item["date_source"]) == ("2026-01-01T00:00:00Z", "file_mtime")


@pytest.fixture
def settings_client(db, tmp_path):
    """An app whose Settings page saves to data/ffdrive.toml, named explicitly, with an admin signed in."""
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out", engines=speaking(talk),
                     settings_path=tmp_path / "data" / "ffdrive.toml")
    with TestClient(app, base_url=LOCAL) as c:
        yield signed_in(c)


def test_video_settings_get_and_put_persist_to_toml_and_reload_job_queue(samples, settings_client, tmp_path, monkeypatch):
    import numpy as np
    import ffdrive.engines.video.saffron as saffron_mod
    from ffdrive.core.settings import load_settings
    from ffdrive.engines.video.interface import Shown, VideoCapture

    expected_engines = [
        {"name": "mint", "role": "Fast, lightweight still-frame baseline"},
        {"name": "ginger", "role": "Multi-layout, PiP and overlay-aware CV"},
        {"name": "pepper", "role": "Speech + CV + LLM chapter planner and shot filter"},
        {"name": "saffron", "role": "Autonomous agentic video curator"},
    ]
    default_ginger = {
        "timeline_fps": 2.0,
        "timeline_width": 640,
        "min_stretch_s": 3.0,
        "min_subhold_s": 2.0,
        "occlusion_bridge_s": 6.0,
        "merge_builds": True,
        "use_attention": True,
    }
    default_pepper = {
        "use_llm": True,
        "llm_model": "llama3.1:8b",
        "ollama_url": "http://127.0.0.1:11434",
    }
    default_saffron = {
        "use_vlm": True,
        "vlm_model": "gemma4:e4b-it-qat",
        "ollama_url": "http://127.0.0.1:11434",
        "max_vlm_calls": 12,
        "read_diagrams": True,
        "rescue_spoken_gaps": True,
        "min_stretch_s": 3.0,
    }

    client = settings_client
    initial = client.get("/api/settings/video")
    assert initial.status_code == 200
    assert initial.json() == {
        "video_engine": "mint",
        "engines": expected_engines,
        "ginger": default_ginger,
        "pepper": default_pepper,
        "saffron": default_saffron,
    }

    # Choosing pepper saves video = "pepper" plus all three engines' options tables
    pepper_put = client.put(
        "/api/settings/video",
        json={
            "video_engine": "pepper",
            "pepper": {"use_llm": False, "llm_model": "gemma4:e4b-it-qat", "ollama_url": "http://127.0.0.1:11434"},
        },
    )
    assert pepper_put.status_code == 200
    expected_after_pepper = {
        "video_engine": "pepper",
        "engines": expected_engines,
        "ginger": default_ginger,
        "pepper": {"use_llm": False, "llm_model": "gemma4:e4b-it-qat", "ollama_url": "http://127.0.0.1:11434"},
        "saffron": default_saffron,
    }
    assert pepper_put.json() == expected_after_pepper
    assert client.get("/api/settings/video").json() == expected_after_pepper

    toml_path = tmp_path / "data" / "ffdrive.toml"
    toml_text = toml_path.read_text(encoding="utf-8")
    assert 'video = "pepper"' in toml_text
    assert "[options.video.ginger]" in toml_text
    assert "[options.video.pepper]" in toml_text
    assert "[options.video.saffron]" in toml_text
    on_disk = load_settings(toml_path)
    assert on_disk.engine("video") == "pepper"
    assert on_disk.options_for("video", "pepper") == {
        "use_llm": False,
        "llm_model": "gemma4:e4b-it-qat",
        "url": "http://127.0.0.1:11434",
    }

    # Invalid settings are refused with 422 and leave ffdrive.toml byte-for-byte untouched
    before_bytes = toml_path.read_bytes()
    bad_cases = [
        ({"video_engine": "pepper", "pepper": {**default_pepper, "llm_model": "   "}}, "the language model needs a name"),
        ({"video_engine": "saffron", "saffron": {**default_saffron, "vlm_model": ""}}, "the vision-language model needs a name"),
        ({"video_engine": "pepper", "pepper": {**default_pepper, "ollama_url": "ftp://x"}}, "Ollama's address must start with http:// or https://"),
        ({"video_engine": "saffron", "saffron": {**default_saffron, "max_vlm_calls": -1}}, "the most model calls must be 0 or more"),
        ({"video_engine": "ginger", "ginger": {**default_ginger, "timeline_fps": 25.0}}, "timeline_fps"),
        ({"video_engine": "nonexistent"}, "no video engine called nonexistent"),
    ]
    for bad_body, message in bad_cases:
        refused = client.put("/api/settings/video", json=bad_body)
        assert refused.status_code == 422
        assert message in refused.json()["detail"]
        assert toml_path.read_bytes() == before_bytes

    # Choosing saffron with max_vlm_calls=0 saves and reloads the job queue so the next recording runs saffron
    real_saffron_create = saffron_mod.create
    captured_runs: list[dict] = []

    class FakeSaffron:
        def __init__(self, opts: dict):
            self.opts = dict(opts)

        def capture(self, video, *, duration_s, work, ocr, progress, log, speech=()):
            import cv2
            captured_runs.append({"video": video.name, "opts": self.opts, "speech": len(speech)})
            progress(1.0, "done")
            frame = np.full((240, 640, 3), 255, dtype=np.uint8)
            cv2.putText(frame, "SAFFRON ENGINE", (40, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (0, 0, 0), 3)
            return VideoCapture(0.0, iter([Shown(0.0, duration_s, "slide", frame, text="SAFFRON ENGINE")]))

    def fake_create(options: dict):
        real_saffron_create(options)  # keep real validation
        return FakeSaffron(options)

    monkeypatch.setattr(saffron_mod, "create", fake_create)
    saffron_put = client.put(
        "/api/settings/video",
        json={"video_engine": "saffron", "saffron": {**default_saffron, "max_vlm_calls": 0}},
    )
    assert saffron_put.status_code == 200
    assert saffron_put.json()["video_engine"] == "saffron"
    assert saffron_put.json()["saffron"]["max_vlm_calls"] == 0

    client.post("/api/add", json={"path": str(folder_with(tmp_path, samples.video))})
    jobs = wait(client)
    assert all(j["status"] == "done" for j in jobs)
    assert len(captured_runs) == 1
    assert captured_runs[0]["opts"]["max_vlm_calls"] == 0
    doc = client.get(f"/api/items/{items(client, 'recording')[0]['id']}").json()
    slides = [s for s in doc["sections"] if s["kind"] == "slide"]
    assert len(slides) == 1 and "saffron" in slides[0]["slide"]["text"].lower()


def test_video_settings_refuses_a_regular_user_and_reads_old_engine_names_from_toml(db, tmp_path):
    toml_path = tmp_path / "data" / "ffdrive.toml"
    toml_path.parent.mkdir(parents=True, exist_ok=True)
    toml_path.write_text('[engines]\nvideo = "sections"\n\n[options.video.sections]\ntimeline_fps = 4.0\n', encoding="utf-8")

    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out", engines=speaking(talk),
                     settings_path=toml_path)
    with TestClient(app, base_url=LOCAL) as admin_c:
        signed_in(admin_c)
        got = admin_c.get("/api/settings/video")
        assert got.status_code == 200
        assert got.json()["video_engine"] == "ginger"
        assert got.json()["ginger"]["timeline_fps"] == 4.0

        user_c = signed_in(TestClient(app, base_url=LOCAL), name="user", role="user")
        assert user_c.get("/api/settings/video").status_code == 403
        assert user_c.put("/api/settings/video", json={"video_engine": "mint"}).status_code == 403


def test_the_folder_picker_answers_an_admin_and_refuses_a_user(client, tmp_path):
    (tmp_path / "Sub").mkdir()
    (tmp_path / "Report.pdf").write_bytes(b"%PDF")

    reply = client.get("/api/fs/browse", params={"path": str(tmp_path)})
    assert reply.status_code == 200
    assert [e["name"] for e in reply.json()["entries"]] == ["Sub", "Report.pdf"]

    missing = client.get("/api/fs/browse", params={"path": str(tmp_path / "missing")})
    assert missing.status_code == 400
    assert missing.json()["detail"].startswith("no such file or folder: ")

    user_client = signed_in(TestClient(client.app, base_url=LOCAL), name="user", role="user")
    assert user_client.get("/api/fs/browse", params={"path": str(tmp_path)}).status_code == 403
    assert user_client.get("/api/fs/inspect", params={"path": str(tmp_path)}).status_code == 403


def test_the_rules_say_which_admin_changed_them_last(client):
    initial = client.get("/api/settings").json()["rules"]
    assert initial["changed_by"] is None
    assert initial["changed_at"] is None

    saved = client.put("/api/settings/rules", json={"unchanged_days": 200}).json()
    assert saved["changed_by"] == "admin"
    assert saved["changed_at"] is not None

    again = client.get("/api/settings").json()["rules"]
    assert again["changed_by"] == "admin"
    assert again["changed_at"] == saved["changed_at"]


def test_opening_an_item_in_the_viewer_records_one_opening_for_its_scanned_copy(client, cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    assert client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"}).status_code == 200
    assert client.post("/api/add", json={"path": str(samples.pdf)}).status_code == 200
    wait(client)
    item_id = items(client, "pdf")[0]["id"]
    assert client.get(f"/api/items/{item_id}").status_code == 200
    assert client.get(f"/api/items/{item_id}").status_code == 200

    rows = cat.connection.execute(
        "SELECT f.path, o.source FROM file_openings o JOIN files f ON f.id = o.file_id"
    ).fetchall()
    assert rows == [(str((team / "Roadmap.pdf").resolve()), "viewer")]


def test_the_access_log_import_answers_its_counts_and_refuses_a_bad_log(client, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    assert client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"}).status_code == 200
    scanned_path = str((team / "Roadmap.pdf").resolve())
    csv_body = (
        f"path,time\n{scanned_path},2026-11-10T09:00:00Z\n{scanned_path},2026-11-11T09:00:00Z\n"
        "/elsewhere/x.pdf,2026-11-11T10:00:00Z\n"
    ).encode("utf-8")

    ok = client.post("/api/settings/access-log", files={"log": ("audit.csv", csv_body, "text/csv")})
    assert ok.status_code == 200
    assert ok.json() == {
        "lines": 3,
        "recorded": 2,
        "repeated": 0,
        "unknown": 1,
        "unknown_examples": ["/elsewhere/x.pdf"],
    }

    bad = client.post("/api/settings/access-log", files={"log": ("audit.csv", b"foo,bar\n", "text/csv")})
    assert bad.status_code == 422
    assert bad.json()["detail"] == (
        "the log needs a first line naming its columns, with path and time; user may be there too"
    )

    binary = client.post("/api/settings/access-log", files={"log": ("audit.csv", b"\x80\x81", "text/csv")})
    assert binary.status_code == 422
    assert binary.json()["detail"] == "the log is not text in UTF-8"

    user_client = signed_in(TestClient(client.app, base_url=LOCAL), name="user", role="user")
    assert user_client.post("/api/settings/access-log", files={"log": ("audit.csv", csv_body, "text/csv")}).status_code == 403


def test_scan_settings_list_each_place_and_save_its_schedule(client, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    assert client.post("/api/scan", json={"path": str(team), "name": "Team site", "kind": "shared_site"}).status_code == 200

    listed = client.get("/api/settings/scans")
    assert listed.status_code == 200
    assert [row["name"] for row in listed.json()] == ["Team site"]

    saved = client.put(
        "/api/settings/scans/Team site",
        json={"scan_every_hours": 24, "size_limit_bytes": 2_000_000_000, "scan_when_full_percent": 90},
    )
    assert saved.status_code == 200
    body = saved.json()
    assert (body["scan_every_hours"], body["size_limit_bytes"], body["scan_when_full_percent"]) == (
        24,
        2_000_000_000,
        90,
    )
    assert body["measured_bytes"] == samples.pdf.stat().st_size
    assert body["fullness"] == "0% of its 2.0 GB limit"

    assert client.put("/api/settings/scans/Team site", json={"scan_every_hours": 0}).status_code == 422
    assert client.put("/api/settings/scans/Missing place", json={"scan_every_hours": 24}).status_code == 404

    user_client = signed_in(TestClient(client.app, base_url=LOCAL), name="user", role="user")
    assert user_client.get("/api/settings/scans").status_code == 403
    assert user_client.put("/api/settings/scans/Team site", json={"scan_every_hours": 24}).status_code == 403


def test_the_map_is_open_to_users_and_shows_only_what_the_active_principals_allow(db, cat, samples, tmp_path):
    eng = place_with(tmp_path / "eng", samples.pdf)
    hr = tmp_path / "hr"
    hr.mkdir()
    (hr / "Roadmap copy.pdf").write_bytes(samples.pdf.read_bytes())

    app = create_app(
        data_dir=tmp_path / "data",
        out_dir=tmp_path / "out",
        engines=speaking(),
        database_url=db,
        principals=frozenset({"eng"}),
    )
    with signed_in(TestClient(app, base_url=LOCAL)) as admin_client:
        assert admin_client.post("/api/scan", json={"path": str(eng), "name": "Eng", "kind": "shared_site"}).status_code == 200
        assert admin_client.post("/api/scan", json={"path": str(hr), "name": "HR", "kind": "shared_site"}).status_code == 200
        assert admin_client.put("/api/settings/places-access", json={"name": "Eng", "principals": ["eng"]}).status_code == 200
        assert admin_client.put("/api/settings/places-access", json={"name": "HR", "principals": ["hr"]}).status_code == 200

        user_client = signed_in(TestClient(app, base_url=LOCAL), name="user", role="user")
        files_reply = user_client.get("/api/relations/files")
        assert files_reply.status_code == 200
        assert [(h["name"], h["place"]) for h in files_reply.json()["hits"]] == [("Roadmap.pdf", "Eng")]

        eng_file_id = files_reply.json()["hits"][0]["file_id"]
        hr_file_id = cat.connection.execute(
            "SELECT f.id FROM files f JOIN places p ON p.id = f.place_id WHERE p.name = 'HR'"
        ).fetchone()[0]

        graph_reply = user_client.get("/api/relations/graph", params={"file": eng_file_id})
        assert graph_reply.status_code == 200
        assert [n["place"] for n in graph_reply.json()["nodes"]] == ["Eng"]
        assert graph_reply.json()["edges"] == []

        hidden = user_client.get("/api/relations/graph", params={"file": hr_file_id})
        assert (hidden.status_code, hidden.json()) == (404, {"detail": "no such file you may open"})
        assert user_client.get("/api/relations/graph", params={"file": eng_file_id, "keep": "bad"}).status_code == 422


def test_working_out_relations_again_is_for_admins(client, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.pdf)
    archive = place_with(tmp_path / "archive", samples.pdf)
    assert client.post("/api/scan", json={"path": str(team), "name": "Team"}).status_code == 200
    assert client.post("/api/scan", json={"path": str(archive), "name": "Archive"}).status_code == 200

    again = client.post("/api/relations/run")
    assert (again.status_code, again.json()) == (200, {"added": 0, "updated": 0, "removed": 0})

    user_client = signed_in(TestClient(client.app, base_url=LOCAL), name="user", role="user")
    assert user_client.post("/api/relations/run").status_code == 403
