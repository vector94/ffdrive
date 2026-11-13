"""Which engine each family uses, and each engine's own options, as ffdrive.toml says.

The file is the one FFDRIVE_SETTINGS names, else ffdrive.toml in the folder ffdrive runs in. Without a file, or
without a line for a family, the family uses today's engine. The file looks like this:

    [engines]
    video = "sections"

    [options.video.sections]
    min_stretch_s = 3.0
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

# Today's engine of each family. A name is a folder under src/ffdrive/engines/<family>/.
DEFAULT_ENGINES = {"speech": "faster_whisper", "video": "stretches", "ocr": "tesseract", "converter": "libreoffice",
                   "embeddings": "embeddinggemma", "answers": "ollama", "search_index": "opensearch",
                   "shrink": "standard"}
SETTINGS_FILE = "ffdrive.toml"


@dataclass(frozen=True)
class Settings:
    engines: dict[str, str]  # family -> the name of the engine it uses
    options: dict[str, dict[str, dict]] = field(default_factory=dict)  # family -> engine name -> that engine's options

    def engine(self, family: str) -> str:
        return self.engines[family]

    def options_for(self, family: str, name: str) -> dict:
        """An engine's options, as a copy: an engine cannot change the settings it was built from."""
        return dict(self.options.get(family, {}).get(name, {}))

    def with_engine(self, family: str, name: str) -> Settings:
        """These settings with `family` switched to engine `name`."""
        if family not in DEFAULT_ENGINES:
            raise ValueError(f"no engine family called {family}; there are: {', '.join(sorted(DEFAULT_ENGINES))}")
        return replace(self, engines={**self.engines, family: name})

    def with_option(self, family: str, name: str, key: str, value: object) -> Settings:
        """These settings with one engine option set, such as the speech model the command line asks for."""
        options = {f: {n: dict(o) for n, o in by_name.items()} for f, by_name in self.options.items()}
        options.setdefault(family, {}).setdefault(name, {})[key] = value
        return replace(self, options=options)

    def with_engine_options(self, family: str, name: str, engine_options: dict) -> Settings:
        """These settings with the full options table for `(family, name)` replaced."""
        if family not in DEFAULT_ENGINES:
            raise ValueError(f"no engine family called {family}; there are: {', '.join(sorted(DEFAULT_ENGINES))}")
        options = {f: {n: dict(o) for n, o in by_name.items()} for f, by_name in self.options.items()}
        options.setdefault(family, {})[name] = dict(engine_options)
        return replace(self, options=options)


def default_settings_path() -> Path:
    """The file FFDRIVE_SETTINGS names, else ffdrive.toml in the current folder."""
    return Path(os.environ.get("FFDRIVE_SETTINGS") or SETTINGS_FILE)


def load_settings(path: Path | None = None) -> Settings:
    """The settings in `path`, else in the file FFDRIVE_SETTINGS names, else in ffdrive.toml here; today's engines
    when there is no such file. Raises ValueError for a family that does not exist."""
    path = Path(path) if path is not None else default_settings_path()
    data = tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    chosen, options = data.get("engines", {}), data.get("options", {})
    for family in (*chosen, *options):
        if family not in DEFAULT_ENGINES:
            raise ValueError(f"no engine family called {family}; there are: {', '.join(sorted(DEFAULT_ENGINES))}")
    return Settings(DEFAULT_ENGINES | chosen,
                    {family: {name: dict(table) for name, table in by_name.items()} for family, by_name in options.items()})


def _toml_key(key: str) -> str:
    return key if key and all(ch.isalnum() or ch in "_-" for ch in key) else json.dumps(key)


def _toml_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"TOML float must be finite, got {value!r}")
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    raise TypeError(f"unsupported TOML setting value: {value!r}")


def save_settings(settings: Settings, path: Path | None = None) -> Path:
    """Atomically write `settings` as TOML to `path` (or `default_settings_path()`)."""
    target = Path(path) if path is not None else default_settings_path()
    for family in (*settings.engines, *settings.options):
        if family not in DEFAULT_ENGINES:
            raise ValueError(f"no engine family called {family}; there are: {', '.join(sorted(DEFAULT_ENGINES))}")

    merged_engines = DEFAULT_ENGINES | settings.engines
    lines = [
        "# Which engine each family uses: the name of a folder under src/ffdrive/engines/<family>/.",
        "[engines]",
    ]
    for family in DEFAULT_ENGINES:
        lines.append(f"{_toml_key(family)} = {_toml_value(merged_engines[family])}")

    ordered_families = [f for f in DEFAULT_ENGINES if f in settings.options]
    for family in ordered_families:
        by_name = settings.options[family]
        for name in sorted(by_name):
            table = by_name[name]
            if not table:
                continue
            lines.append("")
            lines.append(f"[options.{_toml_key(family)}.{_toml_key(name)}]")
            for k, v in table.items():
                lines.append(f"{_toml_key(k)} = {_toml_value(v)}")

    content = "\n".join(lines) + "\n"
    tomllib.loads(content)

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".ffdrive_settings_", suffix=".toml", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_name, target)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return target
