import json
import re
import subprocess
from pathlib import Path

import pytest

from conftest import place_with
from fakes import speaking
from ffdrive.core.models import Sentence
from ffdrive.processing.package import PackageReport
from ffdrive.processing.pdfs import add_pdf
from ffdrive.processing.recordings import process_recording
from ffdrive.core.probe import sha256_of
from ffdrive.storage.scan import scan_place
from ffdrive.engines.video.stretches.stretches import motion_share


def talk(audio, progress):
    return [Sentence(15.0, 18.0, "The launch moves to the second quarter."),
            Sentence(53.0, 55.0, "Thank you, any questions?", unsure=True, speaker="Speaker 1")]


def process(cat, recording, tmp_path, **kwargs):
    return process_recording(recording, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                             engines=kwargs.pop("engines", speaking(talk)), **kwargs)


def manifest_of(report: PackageReport) -> dict:
    return json.loads((report.package_dir / "manifest.json").read_text(encoding="utf-8"))


# --- content.md, transcript.vtt and where the recording came from -----------------------------------------------------

def test_level_a_writes_markdown_vtt_and_origin_provenance(cat, samples, tmp_path):
    team = place_with(tmp_path / "team", samples.video)
    scan_place(cat, team, name="Team site", kind="shared_site")
    add_pdf(cat, samples.pdf)  # so the slides are its pages
    report = process(cat, team / "Kick off.mp4", tmp_path)
    content = (report.package_dir / "content.md").read_text(encoding="utf-8")
    assert content.startswith("# Kick off.mp4\n")
    assert re.search(r"## \[00:1[34]–00:2[34]\] Launch plan", content)  # each slide on screen, with its time
    assert "*From Roadmap.pdf, page 2.*" in content and "The launch moves to the second quarter" in content
    assert "[unsure] Thank you, any questions?" in content
    vtt = (report.package_dir / "transcript.vtt").read_text(encoding="utf-8")
    assert vtt.startswith("WEBVTT\n")
    assert "00:00:15.000 --> 00:00:18.000\nThe launch moves to the second quarter." in vtt
    assert "00:00:53.000 --> 00:00:55.000\n<v Speaker 1>Thank you, any questions?" in vtt
    assert re.search(r"NOTE Slide at 00:00:1[34]\.\d{3}: Launch plan", vtt)
    manifest = manifest_of(report)
    assert (manifest["level"], manifest["motion_warning"]) == ("A", False)
    [origin] = manifest["origins"]
    assert (origin["place_name"], Path(origin["path"]).name, origin["date_source"]) == (
        "Team site", "Kick off.mp4", "file_mtime")
    assert manifest["source"]["path"] == str((team / "Kick off.mp4").resolve()) and manifest["source"]["modified_at"]
    assert "audio" not in manifest and not (report.package_dir / "audio.opus").exists()
    assert cat.package_meta(cat.find_source_by_sha256(sha256_of(samples.video))).level == "A"


def test_the_vtt_never_holds_an_arrow_or_a_blank_line_inside_a_cue(cat, samples, tmp_path):
    def tricky(audio, progress):
        return [Sentence(15.0, 18.0, "Step one --> step two\n\nand three")]

    vtt = (process(cat, samples.video, tmp_path, engines=speaking(tricky)).package_dir / "transcript.vtt").read_text()
    cue = vtt.split("00:00:15.000 --> 00:00:18.000\n", 1)[1].split("\n\n", 1)[0]
    assert cue == "Step one → step two and three"


# --- Level B: the speech kept as sound -------------------------------------------------------------------------------

def test_level_b_encodes_opus_speech_and_records_level(cat, samples, tmp_path):
    report = process(cat, samples.video, tmp_path, level="B")
    opus = report.package_dir / "audio.opus"
    assert opus.is_file() and 0 < opus.stat().st_size < samples.video.stat().st_size
    stream = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(opus)],
                                       capture_output=True, text=True, check=True).stdout)["streams"][0]
    assert (stream["codec_name"], stream["channels"]) == ("opus", 1)
    manifest = manifest_of(report)
    assert (manifest["level"], manifest["audio"]) == ("B", "audio.opus")
    assert "audio.opus" in (report.package_dir / "content.md").read_text(encoding="utf-8")
    assert cat.package_meta(cat.find_source_by_sha256(sha256_of(samples.video))).level == "B"


def test_asking_for_level_b_after_level_a_rebuilds_only_the_package(cat, samples, tmp_path):
    process(cat, samples.video, tmp_path)

    def never(audio, progress):
        raise AssertionError("speech to text ran again")

    report = process(cat, samples.video, tmp_path, level="B", engines=speaking(never))
    assert (report.package_dir / "audio.opus").is_file() and manifest_of(report)["level"] == "B"


def test_adding_a_level_b_recording_again_without_asking_for_sound_keeps_its_sound(cat, samples, tmp_path):
    process(cat, samples.video, tmp_path, level="B")

    def never(audio, progress):
        raise AssertionError("speech to text ran again")

    report = process(cat, samples.video, tmp_path, engines=speaking(never))  # the default level: A
    assert (report.package_dir / "audio.opus").is_file() and manifest_of(report)["level"] == "B"
    assert cat.package_meta(cat.find_source_by_sha256(sha256_of(samples.video))).level == "B"


def test_level_b_of_a_recording_without_sound_keeps_no_audio(cat, samples, tmp_path):
    report = process(cat, samples.video_no_audio, tmp_path, level="B", engines=speaking())
    assert "audio" not in manifest_of(report) and not (report.package_dir / "audio.opus").exists()


# --- continuous motion: a screen demo is not a slide talk ------------------------------------------------------------

def changes(path, rows):
    path.write_text("time_s,changed_pixels\n" + "".join(f"{t:.3f},{n}\n" for t, n in rows))
    return path


def test_motion_share_counts_only_runs_of_five_seconds_or_more(tmp_path):
    frames = [(n / 10, 500 if (n < 30 or 100 <= n < 160) else 0) for n in range(200)]  # 3 s and 6 s of motion
    assert motion_share(changes(tmp_path / "changes.csv", frames), 20.0) == pytest.approx(0.3)


def test_motion_share_is_zero_for_a_missing_or_empty_record(tmp_path):
    assert motion_share(tmp_path / "missing.csv", 20.0) == 0.0
    assert motion_share(changes(tmp_path / "changes.csv", []), 0.0) == 0.0


@pytest.fixture
def motion_clip(tmp_path):
    clip = tmp_path / "Screen demo.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=10", "-t", "20",
                    "-pix_fmt", "yuv420p", str(clip)], check=True, capture_output=True)
    return clip


def test_continuous_motion_video_logs_a_warning_and_marks_content(cat, motion_clip, tmp_path):   # Review Focus 4
    report = process(cat, motion_clip, tmp_path, engines=speaking())
    rec_id = cat.find_source_by_sha256(sha256_of(motion_clip))
    assert cat.package_meta(rec_id).motion_warning is True and manifest_of(report)["motion_warning"] is True
    [entry] = [e for e in cat.last_run_log(rec_id) if e.event == "motion_warning"]
    assert entry.step == "slides" and re.match(r"\d+% of the video shows continuous motion", entry.message)
    assert "continuous motion" in (report.package_dir / "content.md").read_text(encoding="utf-8")


def test_a_package_made_before_content_md_and_vtt_existed_gets_them_without_processing_again(cat, samples, tmp_path):
    report = process(cat, samples.video, tmp_path)
    for name in ("content.md", "transcript.vtt"):
        (report.package_dir / name).unlink()

    def never(audio, progress):
        raise AssertionError("speech to text ran again")

    again = process(cat, samples.video, tmp_path, engines=speaking(never))
    assert (again.package_dir / "content.md").is_file() and (again.package_dir / "transcript.vtt").is_file()


def test_speech_that_takes_too_long_to_encode_fails_loudly_and_leaves_no_half_package(cat, samples, tmp_path,
                                                                                    monkeypatch):
    from ffdrive.processing import package

    real = subprocess.run

    def too_slow(command, **kwargs):  # only the speech kept as sound gets stuck
        if "libopus" in command:
            raise subprocess.TimeoutExpired(command, kwargs.get("timeout"))
        return real(command, **kwargs)

    monkeypatch.setattr(package.subprocess, "run", too_slow)
    with pytest.raises(subprocess.TimeoutExpired) as stopped:
        process(cat, samples.video, tmp_path, level="B")
    assert stopped.value.timeout and stopped.value.timeout > 0  # it was given a time limit
    assert not any((tmp_path / "out").glob(".*.building"))


def test_a_sentence_with_no_length_gets_a_cue_that_lasts(cat, samples, tmp_path):
    def instant(audio, progress):
        return [Sentence(15.0, 15.0, "Hm.")]

    vtt = (process(cat, samples.video, tmp_path, engines=speaking(instant)).package_dir / "transcript.vtt").read_text()
    assert "00:00:15.000 --> 00:00:15.500\nHm." in vtt


def test_chapters_vtt_has_a_chapter_for_each_slide_players_can_jump_to(cat, samples, tmp_path):
    add_pdf(cat, samples.pdf)
    chapters = (process(cat, samples.video, tmp_path).package_dir / "chapters.vtt").read_text(encoding="utf-8")
    assert chapters.startswith("WEBVTT\n")
    assert re.search(r"00:00:1[34]\.\d{3} --> 00:00:2[34]\.\d{3}\nLaunch plan\n", chapters)
    assert "NOTE" not in chapters and chapters.count(" --> ") == 6  # the six slides on screen, the blank left out


# --- packages made before the rename end in ".slim" ---------------------------------------------------------------------

def older_package(report: PackageReport) -> Path:
    """The package as one made before the rename: its folder ends in .slim."""
    older = report.package_dir.with_name(report.package_dir.name.removesuffix(".ffdrive") + ".slim")
    report.package_dir.rename(older)
    return older


def test_a_package_made_under_the_older_ending_is_still_found_and_used(cat, samples, tmp_path):
    older = older_package(process(cat, samples.video, tmp_path))

    def never(audio, progress):
        raise AssertionError("speech to text ran again")

    report = process(cat, samples.video, tmp_path, engines=speaking(never))
    assert report.package_dir == older and not (tmp_path / "out" / "Kick off.ffdrive").exists()


def test_building_a_package_again_moves_it_from_the_older_ending(cat, samples, tmp_path):
    older = older_package(process(cat, samples.video, tmp_path))
    report = process(cat, samples.video, tmp_path, level="B")  # a higher level: built again
    assert report.package_dir == tmp_path / "out" / "Kick off.ffdrive" and (report.package_dir / "audio.opus").is_file()
    assert not older.exists()  # never two packages of one recording
