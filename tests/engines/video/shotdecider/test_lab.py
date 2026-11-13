"""The copy of shotdecider runs on the libraries ffdrive already has: none of the model libraries it was written for."""
import subprocess
import sys

from ffdrive.engines.video.shotdecider.lab.contracts.config import AssetPaths
from ffdrive.engines.video.shotdecider.lab.contracts.schemas import RawSubtitleCue
from ffdrive.engines.video.shotdecider.lab.workers.audio_worker import extract_audio_evidence

FOREIGN = ("llama_cpp", "mediapipe", "rapidocr_onnxruntime", "faster_whisper")


def test_the_copied_code_loads_without_its_own_model_libraries():
    code = ("import importlib, pkgutil, sys; import ffdrive.engines.video.shotdecider.lab as lab; "
            "[importlib.import_module(m.name) for m in pkgutil.walk_packages(lab.__path__, lab.__name__ + '.')]; "
            f"foreign = [m for m in {FOREIGN!r} if m in sys.modules]; print(foreign); sys.exit(bool(foreign))")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


def test_what_was_said_comes_from_ffdrives_transcript(samples, tmp_path):
    said = [RawSubtitleCue(15.0, 18.0, "The launch moves to the second quarter."),
            RawSubtitleCue(53.0, 55.0, "Thank you, any questions?")]
    _, evidence = extract_audio_evidence(samples.video, paths=AssetPaths(root=tmp_path), transcript=said,
                                         force_recompute=True)
    assert evidence.source_kind == "ffdrive_transcript"
    assert [u.text for u in evidence.utterances] == [cue.text for cue in said]
    assert evidence.acoustic_spans  # the sound itself is still measured here


def test_without_a_transcript_nothing_is_said_and_no_speech_model_runs(samples, tmp_path):
    _, evidence = extract_audio_evidence(samples.video, paths=AssetPaths(root=tmp_path), force_recompute=True)
    assert evidence.source_kind == "no_audio" and evidence.utterances == ()
