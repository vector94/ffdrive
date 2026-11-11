import hashlib
import json

import pytest

from slimstore.catalogue import Catalogue
from slimstore.models import Sentence
from slimstore.pdfs import add_pdf
from slimstore.pipeline import process_recording


def fake_transcriber(wav, model_name):
    return [Sentence(15.0, 18.0, "The launch moves to the second quarter."), Sentence(53.0, 55.0, "Thank you, any questions?")]


def run(samples, tmp_path, recording, **kw):
    cat = Catalogue.open(tmp_path / "data" / "catalogue.db"); ids = add_pdf(cat, samples.pdf)
    rep = process_recording(recording, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                            transcriber=kw.pop("transcriber", fake_transcriber), **kw)
    return cat, ids, rep, json.loads((rep.package_dir / "manifest.json").read_text())


def test_sentences_are_linked_to_pdf_slides(samples, tmp_path):
    cat, ids, rep, m = run(samples, tmp_path, samples.video)
    by_id = {s["slide_id"]: s for s in m["slides"]}
    assert set(ids) <= set(by_id)
    assert [[round(a), round(b)] for a, b in by_id[ids[1]]["spans"]] == [[14, 24], [44, 52]]
    assert len([s for s in m["slides"] if "image" in s]) == 1
    assert m["sentences"][0]["slide_id"] == ids[1]
    assert rep.saved_share > 0.5


def test_processing_twice_changes_nothing(samples, tmp_path):   # Review Focus 1
    cat, ids, _, _ = run(samples, tmp_path, samples.video)
    rec = cat.find_source_by_sha256(hashlib.sha256(samples.video.read_bytes()).hexdigest())
    spans, sentences = cat.spans_for(rec), cat.sentences_for(rec)
    process_recording(samples.video, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                      transcriber=lambda *a: pytest.fail("speech should not run again"))
    assert cat.spans_for(rec) == spans and cat.sentences_for(rec) == sentences
    assert cat.get_slide(ids[1]).use_count == 2


def test_force_runs_again_without_duplicates(samples, tmp_path):
    cat, ids, _, _ = run(samples, tmp_path, samples.video)
    process_recording(samples.video, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                      transcriber=fake_transcriber, force=True)
    assert cat.get_slide(ids[1]).use_count == 2


def test_no_sound_gives_slides_only(samples, tmp_path):   # Review Focus 4
    _, _, _, m = run(samples, tmp_path, samples.video_no_audio, transcriber=lambda *a: pytest.fail("no sound"))
    assert m["sentences"] == [] and m["slides"]


def test_no_pictures_gives_sentences_only(samples, tmp_path):   # Review Focus 4
    _, _, _, m = run(samples, tmp_path, samples.audio_only)
    assert m["slides"] == [] and len(m["sentences"]) == 2


def test_existing_subtitles_are_used(samples, tmp_path):
    _, _, _, m = run(samples, tmp_path, samples.subtitled, transcriber=lambda *a: pytest.fail("subtitles exist"))
    assert m["sentences"][0]["text"] == "The launch moves to the second quarter."


def test_a_meeting_layout_still_finds_the_pdf_slides(samples, tmp_path):
    _, ids, _, m = run(samples, tmp_path, samples.meeting)
    assert set(ids) <= {s["slide_id"] for s in m["slides"]}


def test_the_recording_is_never_changed(samples, tmp_path):
    before = hashlib.sha256(samples.video.read_bytes()).hexdigest()
    run(samples, tmp_path, samples.video)
    assert hashlib.sha256(samples.video.read_bytes()).hexdigest() == before


def test_a_missing_package_is_built_again(samples, tmp_path):
    cat, _, first, _ = run(samples, tmp_path, samples.video)
    rep = process_recording(samples.video, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "elsewhere",
                            transcriber=lambda *a: pytest.fail("speech should not run again"))
    assert rep.package_dir == tmp_path / "elsewhere" / "Kick off.slim"
    assert (rep.package_dir / "manifest.json").exists() and rep.after_bytes == first.after_bytes


def test_a_deck_with_no_blank_screen_still_matches_every_pdf_page(samples, tmp_path):
    _, ids, _, m = run(samples, tmp_path, samples.no_blank)
    assert set(ids) <= {s["slide_id"] for s in m["slides"]} and not [s for s in m["slides"] if "image" in s]


def test_slides_saved_but_not_marked_done_are_not_saved_twice(samples, tmp_path, monkeypatch):
    real = Catalogue.mark_step_done
    def stop_after_the_slides(self, recording_id, step):
        if step == "slides":
            raise RuntimeError("power cut")
        real(self, recording_id, step)
    monkeypatch.setattr(Catalogue, "mark_step_done", stop_after_the_slides)
    with pytest.raises(RuntimeError):
        run(samples, tmp_path, samples.video)
    monkeypatch.undo()
    cat, ids, _, _ = run(samples, tmp_path, samples.video)
    rec = cat.find_source_by_sha256(hashlib.sha256(samples.video.read_bytes()).hexdigest())
    assert [[round(sp.start_s), round(sp.end_s)] for sp in cat.spans_for(rec) if sp.slide_id == ids[1]] == [[14, 24], [44, 52]]
    assert cat.get_slide(ids[1]).use_count == 2
