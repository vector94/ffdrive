"""Today's speech engine: faster-whisper on the CPU, in a process of its own, as sentences with times.

This module must not import OpenCV (or anything that does, such as the OCR engine): `transcribe` runs in a
fresh process that imports it again, so faster-whisper's own copy of ffmpeg's libraries never loads next to
OpenCV's.
"""

from __future__ import annotations

import inspect
import multiprocessing
import threading
import wave
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from ffdrive.core.models import Sentence
from ffdrive.core.probe import SAMPLE_RATE
from ffdrive.core.words import words_of

DEFAULT_MODEL = "large-v3-turbo"
TURBO_FALLBACK = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"  # if faster-whisper does not know the name
UNSURE_BELOW = 0.5  # a sentence whose mean word probability is lower is marked unsure
MIN_REPEATS = 3  # this many identical sentences in a row are one sentence repeated by mistake
SENTENCE_END = (".", "?", "!")

class FasterWhisper:
    """Speech to text in a fresh process, passing on how far it has got once a second."""

    def __init__(self, model: str = DEFAULT_MODEL):
        self.model = model

    def transcribe(self, audio: Path, *, progress: Callable[[float], None]) -> list[Sentence]:
        stop = threading.Event()

        def watch():
            while not stop.wait(1.0):
                _pass_on(audio, progress)

        watcher = threading.Thread(target=watch, name="speech-progress", daemon=True)
        watcher.start()
        try:
            return run_isolated(transcribe, audio, model_name=self.model)
        finally:
            stop.set()
            watcher.join()
            _pass_on(audio, progress)  # the last word, so a short recording shows its progress too
            progress_path(audio).unlink(missing_ok=True)


def _pass_on(audio: Path, progress: Callable[[float], None]) -> None:
    done = read_progress(audio)
    if done is not None:
        progress(done)


@dataclass(frozen=True)
class Word:
    start_s: float
    end_s: float
    text: str
    probability: float


def to_sentences(words: list[Word]) -> list[Sentence]:
    """Words joined into sentences, each ending at '.', '?' or '!' or at the last word."""
    sentences: list[Sentence] = []
    current: list[Word] = []
    for i, word in enumerate(words):
        current.append(word)
        if word.text.strip().endswith(SENTENCE_END) or i == len(words) - 1:
            text = " ".join(w.text.strip() for w in current).strip()
            mean = sum(w.probability for w in current) / len(current)
            sentences.append(Sentence(float(current[0].start_s), float(current[-1].end_s), text,
                                      unsure=bool(mean < UNSURE_BELOW)))  # plain values, not numpy ones
            current = []
    return sentences


def _key(sentence: Sentence) -> tuple[str, ...]:
    return tuple(words_of(sentence.text))


def remove_repeats(sentences: list[Sentence]) -> list[Sentence]:
    """Runs of 3 or more identical sentences become one, from the first start to the last end."""
    out: list[Sentence] = []
    i = 0
    while i < len(sentences):
        j = i + 1
        while j < len(sentences) and _key(sentences[j]) == _key(sentences[i]):
            j += 1
        if j - i >= MIN_REPEATS:
            out.append(replace(sentences[i], end_s=sentences[j - 1].end_s))
        else:
            out.extend(sentences[i:j])
        i = j
    return out


def _read_wav(wav: Path) -> np.ndarray:
    """The samples of a 16 kHz mono 16-bit WAV (what extract_audio writes), as floats from -1 to 1."""
    with wave.open(str(wav), "rb") as f:
        if (f.getnchannels(), f.getsampwidth(), f.getframerate()) != (1, 2, SAMPLE_RATE):
            raise ValueError(f"{wav} must be a 16 kHz mono 16-bit WAV, as extract_audio writes")
        frames = f.readframes(f.getnframes())
    return np.frombuffer(frames, np.int16).astype(np.float32) / 32768.0


def transcribe(wav: Path, *, model_name: str = DEFAULT_MODEL) -> list[Sentence]:
    """Sentences spoken in a 16 kHz mono WAV, in English, with Whisper on the CPU."""
    # Read the samples ourselves: faster-whisper 1.2.1 decodes files with an av.open() argument
    # that PyAV 19 removed, and handing it the samples skips its decoder.
    audio = _read_wav(wav)
    from faster_whisper import BatchedInferencePipeline, WhisperModel, available_models

    if model_name == DEFAULT_MODEL and model_name not in available_models():
        model_name = TURBO_FALLBACK
    model = WhisperModel(model_name, device="cpu", compute_type="int8")  # CTranslate2 has no Mac GPU support
    pipeline = BatchedInferencePipeline(model)
    options = dict(language="en", word_timestamps=True, vad_filter=True, batch_size=8)
    if "condition_on_previous_text" in inspect.signature(pipeline.transcribe).parameters:
        options["condition_on_previous_text"] = False  # stops one misheard sentence from repeating
    segments, _ = pipeline.transcribe(audio, **options)
    words: list[Word] = []
    for seg in segments:  # each segment is ready as soon as its part of the sound is done
        words.extend(Word(w.start, w.end, w.word, w.probability) for w in (seg.words or []))
        _write_progress(progress_path(wav), seg.end)
    return remove_repeats(to_sentences(words))


def progress_path(wav: Path) -> Path:
    """Where the speech process writes how far it has got, in seconds of sound, for the main process to read."""
    return wav.with_name(wav.name + ".progress")


def read_progress(wav: Path) -> float | None:
    try:
        return float(progress_path(wav).read_text())
    except (OSError, ValueError):
        return None


def _write_progress(path: Path, seconds: float) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(f"{seconds:.1f}")
    tmp.replace(path)  # the reader never sees half a number


def run_isolated(fn, *args, **kwargs):
    """fn(*args, **kwargs) in a fresh process. If that process dies (out of memory, a crash in native code),
    this raises BrokenProcessPool instead of waiting for ever, as multiprocessing.Pool would."""
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        return pool.submit(fn, *args, **kwargs).result()
