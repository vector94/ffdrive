"""Answers from the passages found: what every pair of answer models does.

One model decides whether passages hold what a question needs; the other writes the answer from them. Shared,
whichever engine runs: searching, choosing the passages, the citations, and saying why there is no answer
(search/ask.py).
"""

from __future__ import annotations

from typing import Protocol


class AnswersUnavailable(Exception):
    """The models cannot answer now; the message says how to start or install them."""


class DecisionModel(Protocol):
    def decide(self, state: str, questions: dict[str, dict]) -> dict[str, dict]:
        """For each question, by name: a `noul` probability, or a `choice` with its `probabilities` and
        `confidence`."""


class Writer(Protocol):
    def write(self, system: str, user: str) -> str:
        """The model's reply to the instructions and the message."""


class AnswerModels(Protocol):
    decision: DecisionModel
    writer: Writer

    def status(self) -> tuple[bool, str]:
        """Whether both models can answer now, and what to say about it: how to start or install what is missing."""
