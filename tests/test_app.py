import shutil
import time

import pytest
from fastapi.testclient import TestClient

from slimstore.models import Sentence
from slimstore.web.app import create_app


def talk(wav, model_name):
    return [Sentence(15.0, 18.0, "The launch moves to the second quarter.")]


@pytest.fixture
def client(db, tmp_path):
    with TestClient(create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out", transcriber=talk)) as c:
        yield c


def test_every_request_closes_its_catalogue(client, monkeypatch):
    from slimstore.catalogue import Catalogue
    closed = []
    real = Catalogue.close
    monkeypatch.setattr(Catalogue, "close", lambda self: (closed.append(1), real(self))[1])
    for _ in range(3):
        client.get("/api/items")
    assert len(closed) == 3


def test_a_job_fails_politely_when_the_database_cannot_be_reached(tmp_path, samples):
    from slimstore.web.jobs import JobQueue
    jobs = JobQueue(data_dir=tmp_path, out_dir=tmp_path / "out", model_name="x", transcriber=talk,
                    database_url="postgresql://slimstore:x@127.0.0.1:1/slimstore")
    jobs.add([samples.pdf])
    end = time.monotonic() + 20
    while jobs.busy() and time.monotonic() < end:
        time.sleep(0.1)
    [job] = jobs.snapshot()
    assert job["status"] == "failed" and "cannot reach the database" in job["message"] and not jobs.busy()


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
    (folder / "sub" / "notes.txt").write_text("not a recording")
    return folder


def items(client, kind):
    return [i for i in client.get("/api/items").json() if i["kind"] == kind]


def test_a_folder_is_processed_pdfs_first_and_other_files_are_listed(samples, client, tmp_path):
    reply = client.post("/api/add", json={"path": str(folder_with(tmp_path, samples.video, samples.pdf))}).json()
    assert reply == {"queued": ["Roadmap.pdf", "Kick off.mp4"], "skipped": ["notes.txt"]}
    jobs = wait(client)
    assert [(j["name"], j["status"], j["step"]) for j in jobs] == [("Roadmap.pdf", "done", "pages"),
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
    assert client.delete(f"/api/items/{rec['id']}").status_code == 200
    assert client.delete(f"/api/items/{pdf['id']}").status_code == 200
    assert client.get("/api/items").json() == []
    assert (folder / "Kick off.mp4").exists() and (folder / "Roadmap.pdf").exists()


def test_a_file_that_cannot_be_read_shows_why(samples, client):
    client.post("/api/add", json={"path": str(samples.broken)})
    job = wait(client)[0]
    assert job["status"] == "failed" and job["message"].startswith("cannot open")


def test_a_path_that_does_not_exist_is_refused(client, tmp_path):
    assert client.post("/api/add", json={"path": str(tmp_path / "nowhere")}).status_code == 400


def test_the_page_loads_and_fetches_nothing_from_the_internet(client):
    for url in ("/", "/static/app.js", "/static/style.css"):
        reply = client.get(url)
        assert reply.status_code == 200 and "http://" not in reply.text and "https://" not in reply.text
    assert "Slimstore" in client.get("/").text


def test_thumbnails_come_only_from_their_own_folder(client):
    assert client.get("/api/thumbnails/..%2Fcatalogue.db").status_code == 404
