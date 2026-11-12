"""Where the search engine and the language models run, and whether they answer, in plain words.

Both run on this computer only: OpenSearch in Docker, the models in Ollama. Nothing here sends content anywhere.
"""
import os

import httpx

TIMEOUT_S = 2.0
START_OPENSEARCH = "start it with docker compose up -d --wait opensearch"
DECISION_MODEL = "nimble:9b-q4_K_M"  # decides whether passages support an answer
ANSWER_MODEL = "gemma4:e4b-it-qat"  # writes the answer from them


def opensearch_url() -> str:
    return os.environ.get("FFDRIVE_OPENSEARCH_URL", "http://127.0.0.1:9200").rstrip("/")


def ollama_url() -> str:
    return os.environ.get("FFDRIVE_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")


def opensearch_status() -> tuple[bool, str]:
    """Whether the search engine answers, and what to say about it."""
    try:
        reply = httpx.get(f"{opensearch_url()}/_cluster/health", timeout=TIMEOUT_S)
        status = reply.json().get("status") if reply.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return False, f"Search is not running: {START_OPENSEARCH}."
    if status not in ("green", "yellow"):
        return False, f"Search is starting or not well (its status is {status or 'unknown'}); wait a moment, or " \
                      f"{START_OPENSEARCH}."
    return True, "Search is running."


def ollama_status(models: tuple[str, ...]) -> tuple[bool, str]:
    """Whether Ollama answers and has every model given, and what to say about it."""
    pulls = " and ".join(f"ollama pull {model}" for model in models)
    try:
        reply = httpx.get(f"{ollama_url()}/api/tags", timeout=TIMEOUT_S)
        installed = {m.get("name") for m in reply.json().get("models", [])} if reply.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        installed = None
    if installed is None:
        return False, f"Answers are not available: start Ollama (ollama serve), then {pulls}."
    missing = [model for model in models if model not in installed]
    if missing:
        return False, "Answers are not available: " + " and ".join(f"ollama pull {model}" for model in missing) + "."
    return True, "Answers are available."
