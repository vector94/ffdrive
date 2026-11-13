import logging
import subprocess
import sys

import numpy as np

from ffdrive.engines.video.stretches.area import SlideArea, find_slide_area
from ffdrive.engines.video.stretches.stretches import SlideChangeDetector, Stretch, capture, changed, find_stretches, split_long
from ffdrive.engines.ocr.tesseract.reading import ocr_text
from ffdrive.core.words import words_of


def test_stretches_follow_the_slide_changes(samples):
    # includes 34 s, where only "1" -> "2" and "120" -> "150" change on an otherwise identical slide
    got = find_stretches(samples.video)
    expected = [(s.start_s, s.end_s) for s in samples.schedule]
    assert len(got) == len(expected)
    for g, (a, b) in zip(got, expected):
        assert abs(g.start_s - a) <= 1.0 and abs(g.end_s - b) <= 1.0


def test_split_long():
    assert split_long([Stretch(0, 300)]) == [Stretch(0, 120), Stretch(120, 240), Stretch(240, 300)]
    assert split_long([Stretch(0, 50)]) == [Stretch(0, 50)]


def test_capture_takes_a_full_size_picture(samples):
    [cap] = capture(samples.video, [Stretch(14.0, 24.0)])
    assert cap.image.shape == (720, 1280, 3) and cap.image.mean() > 100


def test_capture_at_the_very_end_does_not_crash(samples):   # Review Focus 3
    assert len(capture(samples.video, [Stretch(52.0, 60.0)])) == 1


def test_capture_writes_no_files(samples, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    capture(samples.video, [Stretch(0.0, 10.0)])
    assert list(tmp_path.iterdir()) == []


def test_changed_ignores_masked_pixels():
    a = np.zeros((360, 640), np.uint8); b = a.copy(); b[300:340, 500:600] = 255
    mask = np.zeros_like(a, bool); mask[300:340, 500:600] = True
    assert changed(a, b) and not changed(a, b, mask)


def test_a_meeting_layout_gives_the_same_stretches(samples):
    got = find_stretches(samples.meeting, area=find_slide_area(samples.meeting))
    assert len(got) == len(samples.schedule)


def test_change_numbers_are_written_for_tuning(samples, tmp_path):
    find_stretches(samples.video, stats_csv=tmp_path / "changes.csv")
    rows = (tmp_path / "changes.csv").read_text().splitlines()
    assert rows[0] == "time_s,changed_pixels" and len(rows) > 500


def test_capture_cuts_out_the_slide_area(samples):
    area = find_slide_area(samples.meeting)
    [cap] = capture(samples.meeting, [Stretch(14.0, 24.0)], area=area)
    x0, y0, x1, y1 = area.box
    assert cap.image.shape[:2] == (y1 - y0, x1 - x0)


def test_a_slide_area_reaching_the_frame_edge_gives_no_warning(samples, caplog):
    with caplog.at_level(logging.WARNING):
        find_stretches(samples.video, area=SlideArea((160, 0, 1120, 720), None))
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_finding_stretches_never_loads_pyav():
    # PySceneDetect loads PyAV when it can; PyAV's copy of ffmpeg's libraries must not sit next to OpenCV's
    code = "import sys, ffdrive.engines.video.stretches.stretches; sys.exit(sys.modules.get('av') is not None)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


def words_on(capture_):
    return " ".join(words_of(ocr_text(capture_.image)))


def test_a_slide_clicked_past_does_not_take_the_place_of_the_one_before(samples):
    caps = capture(samples.clicked_past, find_stretches(samples.clicked_past))
    assert "kickoff" in words_on(caps[0]) and "120" in words_on(caps[-1])


def test_a_short_last_slide_does_not_take_the_place_of_the_one_before(samples):
    caps = capture(samples.short_last, find_stretches(samples.short_last))
    assert len(caps) == 1 and "kickoff" in words_on(caps[0])


def test_a_recording_with_one_frame_per_picture_gives_every_stretch(samples):
    stretches = find_stretches(samples.changes_only)
    assert [round(s.start_s) for s in stretches] == [0, 10, 14, 24, 34, 44, 52]
    texts = [words_on(c) for c in capture(samples.changes_only, stretches)]
    assert "kickoff" in texts[0] and "launch" in texts[2] and "120" in texts[3] and "150" in texts[4]
    assert "launch" in texts[5] and "questions" in texts[6]


def test_the_detector_keeps_no_frames_for_later():
    assert SlideChangeDetector().event_buffer_length == 0


def test_finding_stretches_reports_how_far_it_has_got(samples):
    seen = []
    find_stretches(samples.video, progress=seen.append)
    assert len(seen) > 5 and seen == sorted(seen) and seen[-1] >= 0.95
