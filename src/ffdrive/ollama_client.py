"""The two language models, both in Ollama on this computer: one decides, the other writes.

The decision model (`nimble`, through Ollama's /v1/systemone) answers questions about a text with a probability or a
choice among options; it never writes text. The writer (`gemma4:e4b`) writes the answer from the passages found.
"""
from __future__ import annotations

from typing import Protocol

import httpx

from ffdrive import services
from ffdrive.services import ANSWER_MODEL, DECISION_MODEL

DECIDE_TIMEOUT_S = 120.0  # the first call loads the model
WRITE_TIMEOUT_S = 300.0


class AnswersUnavailable(Exception):
    """Ollama or a model is missing; the message says how to start or install it."""


class DecisionModel(Protocol):
    def decide(self, state: str, questions: dict[str, dict]) -> dict[str, dict]:
        """For each question, by name: a `noul` probability, or a `choice` with its `probabilities` and
        `confidence`."""


class Writer(Protocol):
    def write(self, system: str, user: str) -> str:
        """The model's reply to the instructions and the message."""


def _unavailable(model: str) -> AnswersUnavailable:
    return AnswersUnavailable(f"Answers are not available: start Ollama (ollama serve), then ollama pull {model}.")


class OllamaDecision:
    def __init__(self, model: str = DECISION_MODEL, url: str | None = None):
        self.model, self.url = model, (url or services.ollama_url()).rstrip("/")

    def decide(self, state: str, questions: dict[str, dict]) -> dict[str, dict]:
        try:
            reply = httpx.post(f"{self.url}/v1/systemone", timeout=DECIDE_TIMEOUT_S,
                               json={"model": self.model, "state": state, "questions": questions})
        except httpx.HTTPError:
            raise _unavailable(self.model) from None
        if reply.status_code == 404:  # Ollama answers, the model is not pulled
            raise AnswersUnavailable(f"Answers are not available: ollama pull {self.model}.")
        if reply.status_code != 200:
            raise AnswersUnavailable(f"The decision model failed ({reply.status_code}): {reply.text[:200]}")
        return reply.json()["answers"]


class OllamaWriter:
    def __init__(self, model: str = ANSWER_MODEL, url: str | None = None):
        self.model, self.url = model, (url or services.ollama_url()).rstrip("/")

    def write(self, system: str, user: str) -> str:
        try:
            reply = httpx.post(f"{self.url}/api/chat", timeout=WRITE_TIMEOUT_S, json={
                "model": self.model, "stream": False, "options": {"temperature": 0.1},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        except httpx.HTTPError:
            raise _unavailable(self.model) from None
        if reply.status_code == 404:
            raise AnswersUnavailable(f"Answers are not available: ollama pull {self.model}.")
        if reply.status_code != 200:
            raise AnswersUnavailable(f"The writing model failed ({reply.status_code}): {reply.text[:200]}")
        return reply.json()["message"]["content"]
