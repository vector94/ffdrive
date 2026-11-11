import json
import subprocess

import pymupdf


def test_sample_video_matches_schedule(samples):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "json", str(samples.video)], capture_output=True, text=True, check=True)
    assert abs(float(json.loads(out.stdout)["format"]["duration"]) - 60.0) < 0.5
    assert samples.video.name == "Kick off.mp4"
    assert [s.label for s in samples.schedule] == ["p1", "blank", "p2", "p3", "p4", "p2", "extra"]
    assert [(s.start_s, s.end_s) for s in samples.schedule][-1] == (52.0, 60.0)


def test_sample_pdf_and_its_copy(samples):
    assert pymupdf.open(samples.pdf).page_count == 4
    assert samples.pdf_copy.name == "Roadmap (1).pdf"
    assert samples.pdf_copy.read_bytes() == samples.pdf.read_bytes()


def test_other_samples(samples):
    assert samples.video_no_audio.exists() and samples.audio_only.exists() and samples.subtitled.exists()
    assert samples.meeting.name == "meeting.mp4"
    assert samples.broken.stat().st_size == 1024
