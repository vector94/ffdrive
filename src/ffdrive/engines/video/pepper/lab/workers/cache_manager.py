"""Type-safe atomic JSON stage cache manager powered by Pydantic v2 TypeAdapter."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

from pydantic import TypeAdapter

T = TypeVar("T")


class CacheManager:
    """Persists and reloads immutable contract DTOs under `assets/cache/<workspace_key>/`."""

    def __init__(self, cache_root: Path) -> None:
        self._cache_root = cache_root

    def stage_path(self, workspace_key: str, stage_filename: str) -> Path:
        return self._cache_root / workspace_key / stage_filename

    def load(self, workspace_key: str, stage_filename: str, schema_cls: type[T]) -> T | None:
        path = self.stage_path(workspace_key, stage_filename)
        if not path.exists():
            return None
        try:
            raw_bytes = path.read_bytes()
            return TypeAdapter(schema_cls).validate_json(raw_bytes)
        except Exception:
            # Corrupted or outdated schema cache: gracefully invalidate
            return None

    def save(self, workspace_key: str, stage_filename: str, data: T, schema_cls: type[T]) -> Path:
        path = self.stage_path(workspace_key, stage_filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        json_bytes = TypeAdapter(schema_cls).dump_json(data, indent=2)
        tmp_path = path.with_suffix(".tmp")
        tmp_path.write_bytes(json_bytes)
        tmp_path.replace(path)
        return path