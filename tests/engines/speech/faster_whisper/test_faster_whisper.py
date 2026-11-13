import os
import subprocess
import sys
import time
import wave
from concurrent.futures.process import BrokenProcessPool

import numpy as np
import pytest

from ffdrive.core.models import Sentence
from ffdrive.core.probe import extract_audio
from ffdrive.engines.speech.faster_whisper import whisper
from ffdrive.engines.speech.faster_whisper.whisper import (FasterWhisper, Word, remove_repeats, run_isolated,
                                                           to_sentences, transcribe)


def test_words_become_sentences_with_times():
    words = [Word(0.0, 0.4, "Welcome", 0.9), Word(0.4, 0.8, "everyone.", 0.9),
             Word(1.0, 1.3, "The", 0.4), Word(1.3, 1.9, "launch", 0.3), Word(1.9, 2.5, "moves.", 0.2)]
    s = to_sentences(words)
    assert [x.text for x in s] == ["Welcome everyone.", "The launch moves."]
    assert (s[0].start_s, s[0].end_s, s[1].start_s, s[1].end_s) == (0.0, 0.8, 1.0, 2.5)
    assert s[1].unsure and not s[0].unsure


def test_sentences_hold_plain_python_values():
    # faster-whisper gives numpy numbers; the sentences are stored as JSON and in SQLite
    s = to_sentences([Word(np.float64(0.0), np.float64(0.5), " Hi.", np.float64(0.3))])[0]
    assert type(s.start_s) is float and type(s.end_s) is float and type(s.unsure) is bool


def test_three_identical_sentences_in_a_row_collapse():
    s = [Sentence(i, i + 1, "Thank you.") for i in range(4)] + [Sentence(5, 6, "Bye.")]
    out = remove_repeats(s)
    assert [x.text for x in out] == ["Thank you.", "Bye."] and out[0].end_s == 4


def test_two_identical_sentences_are_kept():
    s = [Sentence(0, 1, "Yes."), Sentence(1, 2, "Yes.")]
    assert remove_repeats(s) == s


def test_transcribe_refuses_a_wav_that_is_not_16khz_mono(tmp_path):
    p = tmp_path / "stereo.wav"
    with wave.open(str(p), "wb") as f:
        f.setnchannels(2); f.setsampwidth(2); f.setframerate(44100); f.writeframes(b"\0" * 4 * 4410)
    with pytest.raises(ValueError, match="16 kHz mono"):
        transcribe(p, model_name="tiny.en")


def test_the_speech_module_never_loads_opencv():
    # the speech process imports this module again; OpenCV there would bring back the clash
    # between OpenCV's and faster-whisper's copies of ffmpeg's libraries.
    code = "import sys, ffdrive.engines.speech.faster_whisper.whisper; sys.exit('cv2' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


def test_a_speech_process_that_dies_gives_an_error_instead_of_waiting_for_ever():
    # out of memory, or a crash inside CTranslate2: the worker process ends without an answer
    with pytest.raises(BrokenProcessPool):
        run_isolated(os._exit, 3)


@pytest.mark.slow
def test_transcribe_the_sample(samples, tmp_path):
    wav = extract_audio(samples.video, tmp_path / "s.wav")
    said = []
    out = FasterWhisper("tiny.en").transcribe(wav, progress=said.append)
    assert max(said) > 50  # seconds of sound done, passed on from the speech process as it goes
    text = " ".join(s.text.lower() for s in out)
    assert "launch" in text and "quarter" in text
    assert all(0 <= s.start_s < s.end_s <= 60.5 for s in out)
    assert not any(10.5 < s.start_s < 13.5 for s in out)   # the silent blank stretch: no invented text


def test_progress_comes_from_the_speech_process(tmp_path, monkeypatch):
    def halfway_then_done(fn, audio, **kwargs):  # stands in for the speech process
        whisper.progress_path(audio).write_text("30.0")
        time.sleep(1.5)
        return []
    monkeypatch.setattr(whisper, "run_isolated", halfway_then_done)
    said = []
    audio = tmp_path / "sound.wav"
    assert FasterWhisper("tiny.en").transcribe(audio, progress=said.append) == []
    assert said[-1] == 30.0 and not whisper.progress_path(audio).exists()
