import hashlib
import wave

import pytest

from ffdrive.core.probe import UnreadableMediaError, extract_audio, extract_subtitles, probe_media


def test_probe_video_with_sound(samples):
    info = probe_media(samples.video)
    assert info.has_video and info.has_audio and info.subtitle_streams == 0
    assert abs(info.duration_s - 60.0) < 0.5
    assert info.size_bytes == samples.video.stat().st_size
    assert info.sha256 == hashlib.sha256(samples.video.read_bytes()).hexdigest()


def test_probe_video_without_sound(samples):
    info = probe_media(samples.video_no_audio)
    assert info.has_video and not info.has_audio


def test_probe_sound_only(samples):
    info = probe_media(samples.audio_only)
    assert info.has_audio and not info.has_video


def test_probe_broken_file(samples):
    with pytest.raises(UnreadableMediaError):
        probe_media(samples.broken)


def test_extract_audio_is_16k_mono(samples, tmp_path):
    wav = extract_audio(samples.video, tmp_path / "sound.wav")
    with wave.open(str(wav)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        assert abs(w.getnframes() / 16000 - 60.0) < 0.5


def test_extract_audio_leaves_the_recording_unchanged(samples, tmp_path):
    before = hashlib.sha256(samples.video.read_bytes()).hexdigest()
    extract_audio(samples.video, tmp_path / "sound.wav")
    assert hashlib.sha256(samples.video.read_bytes()).hexdigest() == before


def test_extract_subtitles(samples, tmp_path):
    assert extract_subtitles(samples.video, tmp_path / "none.srt") is None
    srt = extract_subtitles(samples.subtitled, tmp_path / "subs.srt")
    assert "The launch moves to the second quarter." in srt.read_text()
