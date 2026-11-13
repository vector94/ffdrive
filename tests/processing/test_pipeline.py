import hashlib
import json
import shutil
from pathlib import Path

import pytest

from fakes import FakeSpeech, speaking
from ffdrive.core.catalogue import Catalogue
from ffdrive.core.models import Sentence
from ffdrive.core.settings import DEFAULT_ENGINES, Settings
from ffdrive.engines import Engines
from ffdrive.processing.pdfs import add_pdf
from ffdrive.processing.recordings import process_recording


def fake_transcriber(audio, progress):
    return [Sentence(15.0, 18.0, "The launch moves to the second quarter."), Sentence(53.0, 55.0, "Thank you, any questions?")]


def run(cat, samples, tmp_path, recording, **kw):
    ids = add_pdf(cat, samples.pdf)
    rep = process_recording(recording, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                            engines=kw.pop("engines", speaking(fake_transcriber)), **kw)
    return cat, ids, rep, json.loads((rep.package_dir / "manifest.json").read_text())


def test_sentences_are_linked_to_pdf_slides(cat, samples, tmp_path):
    cat, ids, rep, m = run(cat, samples, tmp_path, samples.video)
    by_id = {s["slide_id"]: s for s in m["slides"]}
    assert set(ids) <= set(by_id)
    rec = cat.find_source_by_sha256(hashlib.sha256(samples.video.read_bytes()).hexdigest())
    assert cat.package_of(rec) == (rep.package_dir, rep.after_bytes)
    assert [[round(a), round(b)] for a, b in by_id[ids[1]]["spans"]] == [[14, 24], [44, 52]]
    assert len([s for s in m["slides"] if "image" in s]) == 1
    assert m["sentences"][0]["slide_id"] == ids[1]
    assert rep.saved_share > 0.5


def test_processing_twice_changes_nothing(cat, samples, tmp_path):   # Review Focus 1
    cat, ids, _, _ = run(cat, samples, tmp_path, samples.video)
    rec = cat.find_source_by_sha256(hashlib.sha256(samples.video.read_bytes()).hexdigest())
    spans, sentences = cat.spans_for(rec), cat.sentences_for(rec)
    process_recording(samples.video, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                      engines=speaking(lambda *a: pytest.fail("speech should not run again")))
    assert cat.spans_for(rec) == spans and cat.sentences_for(rec) == sentences
    assert cat.get_slide(ids[1]).use_count == 2


def test_force_runs_again_without_duplicates(cat, samples, tmp_path):
    cat, ids, _, _ = run(cat, samples, tmp_path, samples.video)
    process_recording(samples.video, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                      engines=speaking(fake_transcriber), force=True)
    assert cat.get_slide(ids[1]).use_count == 2


def test_no_sound_gives_slides_only(cat, samples, tmp_path):   # Review Focus 4
    _, _, _, m = run(cat, samples, tmp_path, samples.video_no_audio,
                     engines=speaking(lambda *a: pytest.fail("no sound")))
    assert m["sentences"] == [] and m["slides"]


def test_no_pictures_gives_sentences_only(cat, samples, tmp_path):   # Review Focus 4
    _, _, _, m = run(cat, samples, tmp_path, samples.audio_only)
    assert m["slides"] == [] and len(m["sentences"]) == 2


def test_existing_subtitles_are_used(cat, samples, tmp_path):
    _, _, _, m = run(cat, samples, tmp_path, samples.subtitled,
                     engines=speaking(lambda *a: pytest.fail("subtitles exist")))
    assert m["sentences"][0]["text"] == "The launch moves to the second quarter."


def test_a_meeting_layout_still_finds_the_pdf_slides(cat, samples, tmp_path):
    _, ids, _, m = run(cat, samples, tmp_path, samples.meeting)
    assert set(ids) <= {s["slide_id"] for s in m["slides"]}


def test_the_recording_is_never_changed(cat, samples, tmp_path):
    before = hashlib.sha256(samples.video.read_bytes()).hexdigest()
    run(cat, samples, tmp_path, samples.video)
    assert hashlib.sha256(samples.video.read_bytes()).hexdigest() == before


def test_a_missing_package_is_built_again(cat, samples, tmp_path):
    cat, _, first, _ = run(cat, samples, tmp_path, samples.video)
    rep = process_recording(samples.video, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "elsewhere",
                            engines=speaking(lambda *a: pytest.fail("speech should not run again")))
    assert rep.package_dir == tmp_path / "elsewhere" / "Kick off.ffdrive"
    assert (rep.package_dir / "manifest.json").exists() and rep.after_bytes == first.after_bytes


def test_a_deck_with_no_blank_screen_still_matches_every_pdf_page(cat, samples, tmp_path):
    _, ids, _, m = run(cat, samples, tmp_path, samples.no_blank)
    assert set(ids) <= {s["slide_id"] for s in m["slides"]} and not [s for s in m["slides"] if "image" in s]


def test_slides_saved_but_not_marked_done_are_not_saved_twice(db, cat, samples, tmp_path, monkeypatch):
    real = Catalogue.mark_step_done
    def stop_after_the_slides(self, recording_id, step):
        if step == "slides":
            raise RuntimeError("power cut")
        real(self, recording_id, step)
    monkeypatch.setattr(Catalogue, "mark_step_done", stop_after_the_slides)
    with pytest.raises(RuntimeError):
        run(cat, samples, tmp_path, samples.video)
    monkeypatch.undo()
    fresh = Catalogue.open(db)  # a new process: its own connection and fingerprint cache
    try:
        _, ids, _, _ = run(fresh, samples, tmp_path, samples.video)
        _check_saved_once(fresh, ids, samples)
    finally:
        fresh.close()


def _check_saved_once(cat, ids, samples):
    rec = cat.find_source_by_sha256(hashlib.sha256(samples.video.read_bytes()).hexdigest())
    assert [[round(sp.start_s), round(sp.end_s)] for sp in cat.spans_for(rec) if sp.slide_id == ids[1]] == [[14, 24], [44, 52]]
    assert cat.get_slide(ids[1]).use_count == 2


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest_of(report):
    return json.loads((report.package_dir / "manifest.json").read_text())


def test_the_same_recording_by_another_path_is_not_processed_again(cat, samples, tmp_path, monkeypatch):
    cat, ids, first, _ = run(cat, samples, tmp_path, samples.video)
    monkeypatch.chdir(samples.video.parent)
    rep = process_recording(Path(samples.video.name), catalogue=cat, data_dir=tmp_path / "data",
                            out_dir=tmp_path / "out", engines=speaking(lambda *a: pytest.fail("processed again")))
    assert rep.package_dir == first.package_dir and cat.get_slide(ids[1]).use_count == 2
    assert len([s for s in manifest_of(rep)["slides"] if "image" in s]) == 1


def test_a_copy_of_a_recording_under_another_name_is_not_processed_again(cat, samples, tmp_path):
    cat, ids, first, _ = run(cat, samples, tmp_path, samples.video)
    copy = tmp_path / "Kick off (1).mp4"; shutil.copyfile(samples.video, copy)
    rep = process_recording(copy, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                            engines=speaking(lambda *a: pytest.fail("processed again")))
    assert rep.package_dir == first.package_dir and cat.get_slide(ids[1]).use_count == 2


def test_two_recordings_with_the_same_name_keep_their_own_packages(cat, samples, tmp_path):
    jan, feb = tmp_path / "jan" / "talk.mp4", tmp_path / "feb" / "talk.mp4"
    for src, dst in [(samples.video, jan), (samples.no_blank, feb)]:
        dst.parent.mkdir(); shutil.copyfile(src, dst)
    add_pdf(cat, samples.pdf)
    reports = [process_recording(p, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                                 engines=speaking(fake_transcriber)) for p in (jan, feb, jan)]
    assert reports[0].package_dir != reports[1].package_dir and reports[2].package_dir == reports[0].package_dir
    assert [manifest_of(r)["source"]["sha256"] for r in reports] == [sha(jan), sha(feb), sha(jan)]


def test_a_name_with_a_colon_or_a_leading_dash_can_be_processed(cat, samples, tmp_path, monkeypatch):
    odd = tmp_path / "-intro: Q1 review.mp4"; shutil.copyfile(samples.video, odd)
    monkeypatch.chdir(tmp_path)
    ids = add_pdf(cat, samples.pdf)
    rep = process_recording(Path(odd.name), catalogue=cat, data_dir=Path("data"), out_dir=Path("out"),
                            engines=speaking(fake_transcriber))
    assert set(ids) <= {s["slide_id"] for s in manifest_of(rep)["slides"]}


def test_slides_are_matched_while_the_pictures_are_still_being_taken(cat, samples, tmp_path, monkeypatch):
    # so memory holds a few pictures, not one per stretch of a long recording
    import ffdrive.processing.recordings as pipeline
    import ffdrive.engines.video.stretches.stretches as stretches
    from ffdrive.engines.video.sections.stretches import FrameStash
    taken, first_match = [], []
    real_take, real_find = stretches._picture_at, pipeline.find_or_add_slide
    monkeypatch.setattr(stretches, "_picture_at", lambda *a: taken.append(1) or real_take(*a))
    monkeypatch.setattr(pipeline, "find_or_add_slide", lambda *a, **kw: first_match.append(len(taken)) or real_find(*a, **kw))
    run(cat, samples, tmp_path, samples.video,
        engines=Engines(Settings({**DEFAULT_ENGINES, "video": "stretches"}, {}), speech=FakeSpeech(fake_transcriber)))
    assert len(taken) == 7 and first_match[0] < 7

    # sections likewise streams full-size pictures one at a time from its stash while matching runs
    loaded, first_sec_match = [], []
    real_load = FrameStash.load
    monkeypatch.setattr(FrameStash, "load", lambda self, p: loaded.append(1) or real_load(self, p))
    monkeypatch.setattr(pipeline, "find_or_add_slide",
                        lambda *a, **kw: first_sec_match.append(len(loaded)) or real_find(*a, **kw))
    process_recording(
        samples.no_blank,
        catalogue=cat,
        data_dir=tmp_path / "d2",
        out_dir=tmp_path / "o2",
        engines=Engines(Settings({**DEFAULT_ENGINES, "video": "sections"}, {}), speech=FakeSpeech(fake_transcriber)),
    )
    assert len(loaded) >= 4 and first_sec_match[0] == 1


def test_the_video_engine_is_given_the_transcript(cat, samples, tmp_path):
    heard, video = [], Engines().video

    class Listening:  # today's video engine, noting what it is told was said
        def capture(self, recording, **kw):
            heard.append(list(kw["speech"]))
            return video.capture(recording, **kw)

    run(cat, samples, tmp_path, samples.video, engines=speaking(fake_transcriber, video=Listening()))
    assert heard == [fake_transcriber(None, None)]


def recorder():
    seen = []
    return seen, lambda step, fraction=None, detail="": seen.append((step, fraction, detail))


def test_progress_names_each_step_as_it_starts(cat, samples, tmp_path):
    seen, progress = recorder()
    run(cat, samples, tmp_path, samples.video, progress=progress)
    steps = [step for n, (step, _, _) in enumerate(seen) if n == 0 or seen[n - 1][0] != step]
    assert steps == ["check", "speech", "slides", "link", "package"]


def test_speech_progress_comes_from_the_speech_engine(cat, samples, tmp_path):
    def halfway_then_done(audio, progress):  # stands in for the speech engine
        progress(30.0)
        return []
    seen, progress = recorder()
    run(cat, samples, tmp_path, samples.video, engines=speaking(halfway_then_done), progress=progress)
    speech = [(fraction, detail) for step, fraction, detail in seen if step == "speech" and fraction is not None]
    assert speech[-1][0] == pytest.approx(0.5, abs=0.01) and speech[-1][1] == "00:30 of 01:00 transcribed"
    assert ("speech", None, "loading the speech model") in seen  # before the first words are ready


def test_slides_progress_moves_from_start_to_end(cat, samples, tmp_path):
    seen, progress = recorder()
    run(cat, samples, tmp_path, samples.video, progress=progress)
    fractions = [fraction for step, fraction, _ in seen if step == "slides" and fraction is not None]
    assert len(fractions) > 10 and fractions == sorted(fractions) and fractions[-1] == pytest.approx(1.0)
    assert any(detail.startswith("reading picture") for step, _, detail in seen if step == "slides")


def test_a_powerpoint_editing_view_gives_one_slide_per_page(cat, samples, tmp_path):
    # the thumbnails, status bar, webcams and mouse pointer change too; none of them may split or add slides
    _, ids, _, m = run(cat, samples, tmp_path, samples.editing_view)
    assert [s["pdf"]["page"] for s in m["slides"] if "pdf" in s] == [1, 2, 3, 4]
    assert [s for s in m["slides"] if "image" in s] == []  # the black waiting screen is dropped as blank
    page3 = next(s for s in m["slides"] if s.get("pdf", {}).get("page") == 3)
    assert [[round(a), round(b)] for a, b in page3["spans"]] == [[24, 34], [52, 60]]  # the pointer moved at 29 s


def test_silent_recording_with_sidecar_subtitles_keeps_its_sentences(cat, samples, tmp_path):
    silent = tmp_path / "Silent demo.mp4"
    shutil.copyfile(samples.video_no_audio, silent)
    (tmp_path / "Silent demo.vtt").write_text(
        "WEBVTT\n\n00:00:15.000 --> 00:00:18.500\nSilent recording with sidecar captions.\n",
        encoding="utf-8",
    )
    _, ids, _, m = run(cat, samples, tmp_path, silent, engines=speaking(lambda *a: pytest.fail("no sound")))
    assert len(m["sentences"]) == 1
    assert m["sentences"][0]["text"] == "Silent recording with sidecar captions."
    assert m["sentences"][0]["slide_id"] == ids[1]

