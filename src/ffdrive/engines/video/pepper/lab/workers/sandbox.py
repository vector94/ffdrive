"""Running a heavy task. The original ran it in a fresh `spawn` process so llama.cpp and Whisper gave back all their
memory on exit. In ffdrive the language model lives in Ollama's own process and the speech comes from ffdrive, so
nothing heavy is held here: the task runs in this process, under the same name, so the workers call it as they did."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T")


class SandboxExecutionError(RuntimeError):
    """Kept for the original's callers; nothing raises it now."""


def run_in_sandbox(fn: Callable[..., T], *args: Any, timeout_s: float | None = None, **kwargs: Any) -> T:
    """Run `fn` here and return what it returns. `timeout_s` is the original's; the model call has its own."""
    return fn(*args, **kwargs)
