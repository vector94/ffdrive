"""Engines that stand in for the real ones in tests."""

import ffdrive.engines
from ffdrive.engines import Engines

SEARCH_OFF = {"embeddings": None, "search_index": None, "answers": None, "extractor": None}  # as in an app started without them


class FakeSpeech:
    """A speech engine that says the sentences given, or what `say(audio, progress)` gives."""

    model = "fake"

    def __init__(self, say=()):
        self.say = say

    def transcribe(self, audio, *, progress):
        return self.say(audio, progress) if callable(self.say) else list(self.say)


def speaking(say=(), **made) -> Engines:
    """Engines for a test: a speech engine that says `say`; the search model, the search index and the answer models
    off unless given; the rest as ffdrive.toml chooses."""
    return Engines(speech=FakeSpeech(say), **(SEARCH_OFF | made))


def use_engines(monkeypatch, **factories):
    """Every Engines made during this test, the configured ones too, builds these families with these factories, such
    as embeddings=HashEmbedder."""
    real = ffdrive.engines.load
    monkeypatch.setattr(ffdrive.engines, "load", lambda family, settings: factories[family]() if family in factories
                        else real(family, settings))
    monkeypatch.setattr(ffdrive.engines, "_configured", None)  # made again, with these
