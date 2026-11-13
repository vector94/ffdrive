from ffdrive.core.models import Sentence
from ffdrive.processing.transcripts import load_transcript


def test_load_vtt_keeps_speaker_names(tmp_path):
    p = tmp_path / "t.vtt"
    p.write_text("WEBVTT\n\n00:00:01.000 --> 00:00:03.500\n<v Anna>The launch moves.</v>\n")
    assert load_transcript(p) == [Sentence(1.0, 3.5, "The launch moves.", speaker="Anna")]


def test_load_srt(tmp_path):
    p = tmp_path / "t.srt"
    p.write_text("1\n00:00:15,000 --> 00:00:18,000\nThe launch moves to the second quarter.\n")
    assert load_transcript(p) == [Sentence(15.0, 18.0, "The launch moves to the second quarter.")]
