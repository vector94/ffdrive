import os
import subprocess
import sys
import wave
from concurrent.futures.process import BrokenProcessPool

import numpy as np
import pytest

from ffdrive.core.models import Sentence
from ffdrive.core.probe import extract_audio
from ffdrive.transcribe import (Word, load_transcript, read_progress, remove_repeats, run_isolated, to_sentences,
                                  transcribe, transcribe_isolated)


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


def test_load_vtt_keeps_speaker_names(tmp_path):
    p = tmp_path / "t.vtt"
    p.write_text("WEBVTT\n\n00:00:01.000 --> 00:00:03.500\n<v Anna>The launch moves.</v>\n")
    assert load_transcript(p) == [Sentence(1.0, 3.5, "The launch moves.", speaker="Anna")]


def test_load_srt(tmp_path):
    p = tmp_path / "t.srt"
    p.write_text("1\n00:00:15,000 --> 00:00:18,000\nThe launch moves to the second quarter.\n")
    assert load_transcript(p) == [Sentence(15.0, 18.0, "The launch moves to the second quarter.")]


def test_transcribe_refuses_a_wav_that_is_not_16khz_mono(tmp_path):
    p = tmp_path / "stereo.wav"
    with wave.open(str(p), "wb") as f:
        f.setnchannels(2); f.setsampwidth(2); f.setframerate(44100); f.writeframes(b"\0" * 4 * 4410)
    with pytest.raises(ValueError, match="16 kHz mono"):
        transcribe(p, model_name="tiny.en")


def test_the_speech_module_never_loads_opencv():
    # transcribe_isolated's fresh process imports this module; OpenCV there would bring back the clash
    # between OpenCV's and faster-whisper's copies of ffmpeg's libraries.
    code = "import sys, ffdrive.transcribe; sys.exit('cv2' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


def test_a_speech_process_that_dies_gives_an_error_instead_of_waiting_for_ever():
    # out of memory, or a crash inside CTranslate2: the worker process ends without an answer
    with pytest.raises(BrokenProcessPool):
        run_isolated(os._exit, 3)


@pytest.mark.slow
def test_transcribe_the_sample(samples, tmp_path):
    wav = extract_audio(samples.video, tmp_path / "s.wav")
    out = transcribe_isolated(wav, "tiny.en")
    assert read_progress(wav) > 50  # seconds of sound done, written by the speech process as it goes
    text = " ".join(s.text.lower() for s in out)
    assert "launch" in text and "quarter" in text
    assert all(0 <= s.start_s < s.end_s <= 60.5 for s in out)
    assert not any(10.5 < s.start_s < 13.5 for s in out)   # the silent blank stretch: no invented text
