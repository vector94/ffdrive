"""The processing log: each run records what every step decided and why, and the app serves the latest run."""

import hashlib

import pytest
from fastapi.testclient import TestClient

from conftest import place_with
from fakes import speaking
from signing_in import signed_in
from ffdrive.processing.library import delete_results
from ffdrive.core.models import Sentence
from ffdrive.processing.pdfs import add_pdf
from ffdrive.processing.recordings import process_recording
from ffdrive.storage.scan import scan_place
from ffdrive.engines.ocr.interface import Reading
from ffdrive.engines.ocr.tesseract import TesseractOcr
from ffdrive.web.app import create_app

LOCAL = "http://127.0.0.1"


def fake_transcriber(audio, progress):
    return [Sentence(15.0, 18.0, "The launch moves to the second quarter."),
            Sentence(53.0, 55.0, "Thank you, any questions?")]


def process(cat, tmp_path, recording, **kw):
    """Process a recording; returns its id."""
    process_recording(recording, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                      engines=speaking(fake_transcriber), **kw)
    return cat.find_source_by_sha256(hashlib.sha256(recording.read_bytes()).hexdigest())


@pytest.fixture
def kick_off(cat, samples, tmp_path):
    """Kick off.mp4, processed once after its PDF; its id."""
    add_pdf(cat, samples.pdf)
    return process(cat, tmp_path, samples.video)


def test_a_run_records_each_decision(cat, kick_off):
    entries = cat.last_run_log(kick_off)
    assert [(e.step, e.event) for e in entries][:3] == [("check", "file"), ("speech", "transcript"), ("slides", "area")]
    assert [(e.step, e.event) for e in entries][-2:] == [("link", "linked"), ("package", "package")]
    blank = [e for e in entries if e.event == "blank"]
    assert len(blank) == 1 and blank[0].message.startswith("00:10–00:14")  # the sample's blank screen, 10 s to 14 s
    matched = [e for e in entries if e.event == "matched"]
    assert {e.data["reason"] for e in matched} >= {"PDF page, words agree", "new slide"}
    assert all(set(e.data) >= {"slide_id", "reason", "distance", "similarity", "start_s", "end_s"} for e in matched)
    assert len({e.run_id for e in entries}) == 1


def test_each_entry_reads_as_a_plain_line(cat, kick_off):
    entries = {(e.step, e.event): e for e in cat.last_run_log(kick_off)}
    assert entries["speech", "transcript"].message == "2 sentences from 00:15 to 00:55, by speech to text"
    assert entries["speech", "transcript"].data["source"] == "speech to text"
    assert entries["link", "linked"].message == "2 of 2 sentences linked to a slide"
    assert entries["slides", "area"].data["how"] in ("framed", "groups", "whole picture")
    assert entries["package", "package"].message.endswith("saved")
    assert "→" in entries["package", "package"].message


def test_processing_again_starts_a_new_run(cat, tmp_path, samples, kick_off):
    first = cat.last_run_log(kick_off)
    process(cat, tmp_path, samples.video, force=True)
    again = cat.last_run_log(kick_off)
    assert len({e.run_id for e in again}) == 1 and again[0].run_id != first[0].run_id
    assert [(e.step, e.event) for e in again] == [(e.step, e.event) for e in first]
    runs = cat.connection.execute("SELECT count(DISTINCT run_id) FROM process_log WHERE content_id = %s", (kick_off,))
    assert runs.fetchone()[0] == 1  # the log lives and dies with the results it explains


def steps(entries):
    return [(e.step, e.event) for e in entries]


def test_a_run_that_resumes_keeps_its_log(cat, tmp_path, samples, kick_off):
    first = cat.last_run_log(kick_off)
    cat.connection.execute("DELETE FROM steps WHERE content_id = %s AND step = 'package'", (kick_off,))  # stopped there
    process(cat, tmp_path, samples.video)
    after = cat.last_run_log(kick_off)
    assert {e.run_id for e in after} == {first[0].run_id}  # the same run, so the slides' decisions still show
    assert steps(after) == steps(first)  # linking and packing told once, as they were done again


def test_a_run_stopped_inside_the_slides_tells_each_step_once(cat, tmp_path, samples, kick_off):
    first = cat.last_run_log(kick_off)
    cat.connection.execute("DELETE FROM steps WHERE content_id = %s AND step IN ('slides', 'package')", (kick_off,))
    process(cat, tmp_path, samples.video)
    after = cat.last_run_log(kick_off)
    assert {e.run_id for e in after} == {first[0].run_id}
    assert steps(after) == steps(first)  # no slide area, stretch or match told twice


def test_the_transcripts_source_is_named(cat, tmp_path, samples):
    rec = process(cat, tmp_path, samples.subtitled)
    transcript = next(e for e in cat.last_run_log(rec) if e.event == "transcript")
    assert transcript.data["source"] == "subtitles"
    assert transcript.message.endswith("read from the file's subtitles")


def test_deleting_a_recording_deletes_its_log(cat, tmp_path, samples, kick_off):
    scan_place(cat, place_with(tmp_path / "team", samples.video), name="Team site")  # the file stays known
    delete_results(cat, kick_off, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    assert cat.last_run_log(kick_off) == []


def test_the_app_serves_the_latest_run_and_an_empty_one_for_older_recordings(db, cat, tmp_path, kick_off):
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "out", engines=speaking(fake_transcriber))
    with signed_in(TestClient(app, base_url=LOCAL)) as client:
        entries = client.get(f"/api/items/{kick_off}/log").json()
        missing = client.get("/api/items/999999/log")
        cat.connection.execute("DELETE FROM process_log WHERE content_id = %s", (kick_off,))  # processed before the log
        older = client.get(f"/api/items/{kick_off}/log").json()
    assert (entries[0]["step"], entries[0]["event"]) == ("check", "file")
    assert set(entries[0]) == {"run_id", "at", "step", "event", "message", "data"}
    assert missing.status_code == 404
    assert older == []


def test_a_stretch_shorter_than_a_second_says_how_long():
    from ffdrive.core.readable import span
    assert span(0.0, 0.7) == "00:00 (0.7 s)"  # as the lecture's black start, not "00:00–00:00"
    assert span(10.0, 14.0) == "00:10–00:14"


def test_a_partly_read_slide_is_flagged_in_the_log_the_document_and_the_library(db, cat, samples, tmp_path,
                                                                                 monkeypatch):
    monkeypatch.setattr(TesseractOcr, "read_closely", lambda self, image: Reading("Questions\nThank you", 0.62))
    add_pdf(cat, samples.pdf)
    rec = process(cat, tmp_path, samples.video)  # its only new picture is the "Questions" slide
    [flag] = [e for e in cat.last_run_log(rec) if e.event == "partly read"]
    assert flag.message.startswith('00:52–01:00 slide') and "62% of what is drawn on it is not in its text" in flag.message
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "out", engines=speaking(fake_transcriber))
    with signed_in(TestClient(app, base_url=LOCAL)) as client:
        shown = [s["slide"] for s in client.get(f"/api/items/{rec}").json()["sections"] if s["slide"]]
        row = next(item for item in client.get("/api/items").json() if item["id"] == rec)
    questions = next(slide for slide in shown if slide["source"] == {"picture": True})
    assert questions["partly_read"] is True and questions["text"] == "Questions\nThank you"  # the closer reading
    assert all(slide["partly_read"] is False for slide in shown if "pdf" in slide["source"])  # PDF text is exact
    assert row["partly_read_slides"] == 1
