"""Which engine each family uses, and each engine's own options, as ffdrive.toml says.

The file is the one FFDRIVE_SETTINGS names, else ffdrive.toml in the folder ffdrive runs in. Without a file, or
without a line for a family, the family uses today's engine. The file looks like this:

    [engines]
    video = "sections"

    [options.video.sections]
    min_stretch_s = 3.0
"""

from __future__ import annotations

import os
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

    def with_option(self, family: str, name: str, key: str, value: object) -> Settings:
        """These settings with one engine option set, such as the speech model the command line asks for."""
        options = {f: {n: dict(o) for n, o in by_name.items()} for f, by_name in self.options.items()}
        options.setdefault(family, {}).setdefault(name, {})[key] = value
        return replace(self, options=options)


def load_settings(path: Path | None = None) -> Settings:
    """The settings in `path`, else in the file FFDRIVE_SETTINGS names, else in ffdrive.toml here; today's engines
    when there is no such file. Raises ValueError for a family that does not exist."""
    path = Path(path or os.environ.get("FFDRIVE_SETTINGS") or SETTINGS_FILE)
    data = tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    chosen, options = data.get("engines", {}), data.get("options", {})
    for family in (*chosen, *options):
        if family not in DEFAULT_ENGINES:
            raise ValueError(f"no engine family called {family}; there are: {', '.join(sorted(DEFAULT_ENGINES))}")
    return Settings(DEFAULT_ENGINES | chosen,
                    {family: {name: dict(table) for name, table in by_name.items()} for family, by_name in options.items()})
