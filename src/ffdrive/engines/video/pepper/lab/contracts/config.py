"""Centralized directory paths and AI runtime configurations."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[3]


@dataclass(frozen=True, slots=True)
class AssetPaths:
    root: Path = field(default_factory=_default_project_root)

    @property
    def assets_dir(self) -> Path:
        return self.root / "assets"

    @property
    def videos_dir(self) -> Path:
        return self.assets_dir / "videos"

    @property
    def audios_dir(self) -> Path:
        return self.assets_dir / "audios"

    @property
    def slides_dir(self) -> Path:
        return self.assets_dir / "slides"

    @property
    def cache_dir(self) -> Path:
        return self.assets_dir / "cache"

    @property
    def debug_dir(self) -> Path:
        return self.assets_dir / "debug"

    @property
    def whisper_model_dir(self) -> Path:
        return self.assets_dir / "models" / "whisper" / "whisper-large-v3"

    @property
    def llama_gguf_path(self) -> Path:
        return self.assets_dir / "models" / "llm" / "llama-3.1-8b" / "llama-3.1-8b.gguf"

    @property
    def mediapipe_tflite_path(self) -> Path:
        """The face model that stands in for MediaPipe's person model (the name is the original's). It ships with the
        engine, wherever the assets are."""
        return Path(__file__).resolve().parents[2] / "models" / "face_detection_yunet_2023mar.onnx"


@dataclass(frozen=True, slots=True)
class AIRuntimeConfig:
    device_preference: str = "auto"  # "auto" | "cuda" | "cpu"
    cpu_threads: int = field(default_factory=lambda: max(2, (os.cpu_count() or 8) // 2))
    whisper_beam_size: int = 5
    llama_ctx_size: int = 8192
    llama_gpu_layers: int = -1  # -1 offloads all layers when CUDA wheel is active; safely ignored on CPU
    llm_model: str = "llama3.1:8b"  # the Ollama model the planner asks
    ollama_url: str = "http://127.0.0.1:11434"
    llm_timeout_s: float = 300.0  # one planning answer, on a laptop