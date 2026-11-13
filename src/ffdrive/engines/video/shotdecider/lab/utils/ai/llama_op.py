"""The planner's language model, asked through Ollama, which this laptop already runs, in place of the original's
llama.cpp and GGUF file. Ollama keeps the model in its own process, so nothing has to be freed here. The class keeps
the original's name and methods, so the workers call it as they did."""

from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path
from typing import Any, Self

from ffdrive.engines.video.shotdecider.lab.contracts.config import AIRuntimeConfig

_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


class LlmUnavailable(RuntimeError):
    """Ollama cannot be reached, or does not answer."""


def llm_ready(url: str, model: str) -> bool:
    """Whether Ollama at `url` answers and has `model`."""
    try:
        with urllib.request.urlopen(f"{url.rstrip('/')}/api/tags", timeout=3) as reply:
            names = {entry.get("name", "") for entry in json.load(reply).get("models", [])}
    except (OSError, ValueError):
        return False
    wanted = model.strip()
    return wanted in names or f"{wanted}:latest" in names


class LlamaOperator:
    """`gguf_path` is the original's and is not used: Ollama has the model, named in `runtime.llm_model`."""

    def __init__(self, gguf_path: Path, runtime: AIRuntimeConfig | None = None) -> None:
        self._runtime = runtime or AIRuntimeConfig()

    def load(self) -> Self:
        return self

    def generate_text(self, system_prompt: str, user_prompt: str, *, max_tokens: int = 1024,
                      temperature: float = 0.1) -> str:
        return self._chat(system_prompt, user_prompt, max_tokens=max_tokens, temperature=temperature, as_json=False)

    def generate_json(self, system_prompt: str, user_prompt: str, *, max_tokens: int = 1024,
                      temperature: float = 0.0) -> dict[str, Any]:
        """Ask in Ollama's JSON mode, so the answer is JSON; a block inside other text is taken as a fallback."""
        raw = self._chat(system_prompt, user_prompt, max_tokens=max_tokens, temperature=temperature, as_json=True)
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            match = _JSON_BLOCK_RE.search(raw)
            if match:
                return json.loads(match.group(0))
            raise

    def _chat(self, system_prompt: str, user_prompt: str, *, max_tokens: int, temperature: float,
              as_json: bool) -> str:
        runtime = self._runtime
        body: dict[str, Any] = {
            "model": runtime.llm_model,
            "stream": False,
            "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
            "options": {"temperature": temperature, "num_predict": max_tokens, "num_ctx": runtime.llama_ctx_size},
        }
        if as_json:
            body["format"] = "json"
        request = urllib.request.Request(f"{runtime.ollama_url.rstrip('/')}/api/chat", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=runtime.llm_timeout_s) as reply:
                return str(json.load(reply)["message"]["content"]).strip()
        except (OSError, ValueError, KeyError) as error:
            raise LlmUnavailable(f"cannot reach Ollama at {runtime.ollama_url} for {runtime.llm_model}: {error}") \
                from error

    def close(self) -> None:
        pass

    def __enter__(self) -> Self:
        return self.load()

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()
