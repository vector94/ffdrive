"""pepper: the speech + CV + LLM chapter planner and shot filter (formerly "shotdecider"). It is the teammate's
screenshot decider (slimstore-vision-lab), which listens as well as looks. It plans the talk with a language model,
proposes the moments worth a screenshot and judges each one. It runs on this laptop's libraries: Ollama for the
language model, Tesseract for words, OpenCV for faces, and ffdrive's own transcript for what was said."""

from __future__ import annotations

import os

from ffdrive.engines.video.interface import VideoEngine
from ffdrive.engines.video.pepper.engine import ShotDeciderEngine
from ffdrive.engines.video.pepper.lab.contracts.config import AIRuntimeConfig

DEFAULT_LLM_MODEL = "llama3.1:8b"  # the model the planner's prompts were written for
LOCAL_OLLAMA = "http://127.0.0.1:11434"


def create(options: dict) -> VideoEngine:
    """Options: `use_llm` (true: ask the language model when Ollama has it), `llm_model` ("llama3.1:8b") and `url`
    (else FFDRIVE_OLLAMA_URL, else this laptop's Ollama)."""
    model = str(options.get("llm_model", DEFAULT_LLM_MODEL)).strip()
    if not model:
        raise ValueError("the language model needs a name")

    if "url" in options:
        url = str(options["url"]).strip().rstrip("/")
    else:
        url = (os.environ.get("FFDRIVE_OLLAMA_URL") or LOCAL_OLLAMA).strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise ValueError("Ollama's address must start with http:// or https://")

    use_llm = options.get("use_llm", True)
    if not isinstance(use_llm, bool):
        raise ValueError(f"expected true or false, got {use_llm!r}")

    runtime = AIRuntimeConfig(llm_model=model, ollama_url=url)
    return ShotDeciderEngine(runtime, use_llm=use_llm)
