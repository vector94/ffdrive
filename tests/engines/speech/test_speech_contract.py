"""What every speech engine must do, whichever it is: hand back sentences with times, saying how far it has got."""
import wave

import pytest

from ffdrive.core.models import Sentence
from ffdrive.core.settings import DEFAULT_ENGINES, Settings
from ffdrive.engines import available, load

LIGHT = {"faster_whisper": {"model": "tiny.en"}}  # options for a small model, so the test downloads little


@pytest.fixture(params=available("speech"))
def engine(request):
    name = request.param
    return load("speech", Settings({**DEFAULT_ENGINES, "speech": name}, {"speech": {name: LIGHT.get(name, {})}}))


def test_todays_speech_engine_is_there():
    assert DEFAULT_ENGINES["speech"] in available("speech")


@pytest.mark.slow
def test_a_speech_engine_gives_sentences_and_says_how_far_it_has_got(engine, tmp_path):
    silence = tmp_path / "silence.wav"
    with wave.open(str(silence), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000); f.writeframes(b"\0\0" * 32000)  # two seconds
    said = []
    sentences = engine.transcribe(silence, progress=said.append)
    assert isinstance(sentences, list) and all(isinstance(s, Sentence) for s in sentences)
    assert all(0 <= seconds <= 2.0 for seconds in said)
    assert isinstance(engine.model, str) and engine.model
