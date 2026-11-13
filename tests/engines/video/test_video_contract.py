"""What every video engine must do, whichever it is: hand back the settled states of a recording in time order, each
within the recording, with a picture, saying how far it has got."""
import numpy as np
import pytest

from ffdrive.core.models import Sentence
from ffdrive.core.probe import probe_media
from ffdrive.core.settings import DEFAULT_ENGINES, Settings
from ffdrive.engines import Engines, available, load
from ffdrive.engines.video.interface import VideoCapture


@pytest.fixture(params=available("video"))
def engine(request):
    return load("video", Settings({**DEFAULT_ENGINES, "video": request.param}, {}))


def test_todays_video_engine_is_there():
    assert DEFAULT_ENGINES["video"] in available("video")


def test_a_video_engine_hands_back_what_was_shown_in_time_order(engine, samples, tmp_path):
    info = probe_media(samples.video_no_audio)
    said, decided = [], []
    capture = engine.capture(samples.video_no_audio, duration_s=info.duration_s, work=tmp_path, ocr=Engines().ocr,
                             progress=lambda fraction, text: said.append(fraction),
                             log=lambda event, message, data: decided.append(event))
    assert isinstance(capture, VideoCapture) and 0 <= capture.motion_share <= 1
    shown = list(capture.shown)
    assert any(item.kind == "slide" for item in shown)
    assert all(item.kind in ("slide", "speaker") for item in shown)
    assert all(0 <= item.start_s < item.end_s <= info.duration_s + 0.5 for item in shown)
    assert all(a.end_s <= b.start_s + 0.01 for a, b in zip(shown, shown[1:]))  # in time order, never overlapping
    assert all(item.picture.dtype == np.uint8 and item.picture.ndim == 3 and item.picture.shape[2] == 3
               for item in shown)
    assert said and all(0 <= f <= 1 for f in said) and said == sorted(said)  # never goes back
    assert all(isinstance(event, str) for event in decided)


def test_a_video_engine_takes_what_was_said(engine, samples, tmp_path):
    info = probe_media(samples.video_no_audio)
    said = [Sentence(1.0, 2.5, "Here is the roadmap."), Sentence(4.0, 6.0, "The launch moves to the second quarter.")]
    capture = engine.capture(samples.video_no_audio, duration_s=info.duration_s, work=tmp_path, ocr=Engines().ocr,
                             progress=lambda fraction, text: None, log=lambda event, message, data: None, speech=said)
    assert any(item.kind == "slide" for item in capture.shown)
