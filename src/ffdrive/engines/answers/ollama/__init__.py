"""Today's answer models, both in Ollama on this computer: one decides, the other writes.

The decision model (`nimble`, through Ollama's /v1/systemone) answers questions about a text with a probability or a
choice among options; it never writes text. The writer (`gemma4:e4b`) writes the answer from the passages found.
"""

from __future__ import annotations

import os

import httpx

from ffdrive.engines.answers.interface import AnswerModels, AnswersUnavailable

DECISION_MODEL = "nimble:9b-q4_K_M"  # decides whether passages support an answer
ANSWER_MODEL = "gemma4:e4b-it-qat"  # writes the answer from them
DECIDE_TIMEOUT_S = 120.0  # the first call loads the model
WRITE_TIMEOUT_S = 300.0
TIMEOUT_S = 2.0  # for asking whether Ollama runs


def create(options: dict) -> AnswerModels:
    """Options: `decision_model` and `answer_model` (else today's), and `url` (else FFDRIVE_OLLAMA_URL, else this
    laptop's Ollama)."""
    return OllamaModels(options.get("decision_model", DECISION_MODEL), options.get("answer_model", ANSWER_MODEL),
                        options.get("url"))


class OllamaModels:
    def __init__(self, decision_model: str = DECISION_MODEL, answer_model: str = ANSWER_MODEL, url: str | None = None):
        self.url = url
        self.decision = OllamaDecision(decision_model, url)
        self.writer = OllamaWriter(answer_model, url)

    def status(self) -> tuple[bool, str]:
        return ollama_status((self.decision.model, self.writer.model), self.url)


def ollama_url() -> str:
    return os.environ.get("FFDRIVE_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")


def ollama_status(models: tuple[str, ...], url: str | None = None) -> tuple[bool, str]:
    """Whether Ollama answers and has every model given, and what to say about it."""
    pulls = " and ".join(f"ollama pull {model}" for model in models)
    try:
        reply = httpx.get(f"{(url or ollama_url()).rstrip('/')}/api/tags", timeout=TIMEOUT_S)
        installed = {m.get("name") for m in reply.json().get("models", [])} if reply.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        installed = None
    if installed is None:
        return False, f"Answers are not available: start Ollama (ollama serve), then {pulls}."
    missing = [model for model in models if model not in installed]
    if missing:
        return False, "Answers are not available: " + " and ".join(f"ollama pull {model}" for model in missing) + "."
    return True, "Answers are available."


def _unavailable(model: str) -> AnswersUnavailable:
    return AnswersUnavailable(f"Answers are not available: start Ollama (ollama serve), then ollama pull {model}.")


class OllamaDecision:
    def __init__(self, model: str = DECISION_MODEL, url: str | None = None):
        self.model, self.url = model, (url or ollama_url()).rstrip("/")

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
        self.model, self.url = model, (url or ollama_url()).rstrip("/")

    def write(self, system: str, user: str) -> str:
        try:
            reply = httpx.post(f"{self.url}/api/chat", timeout=WRITE_TIMEOUT_S, json={
                "model": self.model, "stream": False, "keep_alive": "30m", "options": {"temperature": 0.1},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        except httpx.HTTPError:
            raise _unavailable(self.model) from None
        if reply.status_code == 404:
            raise AnswersUnavailable(f"Answers are not available: ollama pull {self.model}.")
        if reply.status_code != 200:
            raise AnswersUnavailable(f"The writing model failed ({reply.status_code}): {reply.text[:200]}")
        return reply.json()["message"]["content"]
