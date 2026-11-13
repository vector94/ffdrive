"""Engines that stand in for the real ones in tests."""

from ffdrive.engines import Engines


class FakeSpeech:
    """A speech engine that says the sentences given, or what `say(audio, progress)` gives."""

    model = "fake"

    def __init__(self, say=()):
        self.say = say

    def transcribe(self, audio, *, progress):
        return self.say(audio, progress) if callable(self.say) else list(self.say)


def speaking(say=()) -> Engines:
    """The engines ffdrive.toml chooses, with a speech engine that says `say`."""
    return Engines(speech=FakeSpeech(say))
