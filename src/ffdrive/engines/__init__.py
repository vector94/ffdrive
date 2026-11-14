"""The engines: the parts of ffdrive that can be swapped, such as the video engine.

Each family has one interface, engines/<family>/interface.py, and one folder per engine, engines/<family>/<name>/,
whose __init__.py has create(options) that builds it. Which engine a family uses is chosen in ffdrive.toml (see
core/settings.py).

Kept light: the command line imports this module, and each engine's own libraries load only when it is first used.
"""

from __future__ import annotations

import importlib
import threading
from importlib import resources

from ffdrive.core.settings import DEFAULT_ENGINES, Settings, load_settings

FAMILIES = tuple(DEFAULT_ENGINES)
_configured: Engines | None = None
_configured_lock = threading.Lock()


class UnknownEngine(ValueError):
    """The settings name an engine that has no folder."""


def available(family: str) -> list[str]:
    """The engines a family has: the folders under engines/<family>/ holding an __init__.py, by name."""
    folder = resources.files("ffdrive.engines").joinpath(family)
    if not folder.is_dir():
        return []
    return sorted(entry.name for entry in folder.iterdir()
                  if entry.is_dir() and entry.joinpath("__init__.py").is_file())


def load(family: str, settings: Settings) -> object:
    """Build the engine the settings choose for a family, with its options."""
    name = settings.engine(family)
    _must_exist(family, name)
    module = importlib.import_module(f"ffdrive.engines.{family}.{name}")
    return module.create(settings.options_for(family, name))


def _must_exist(family: str, name: str) -> None:
    there = available(family)
    if name not in there:
        raise UnknownEngine(f"no {family} engine called {name}; there are: {', '.join(there) or 'none'}")


class Engines:
    """The engine of each family, built on first use and kept. Engines given by hand, such as fakes in tests, are
    used as they are; a family given as None is off, as search by meaning is in an app without a search model. The
    command line and the app make one at start and pass it down."""

    def __init__(self, settings: Settings | None = None, **made: object):
        for family in made:
            if family not in FAMILIES:
                raise TypeError(f"no engine family called {family}; there are: {', '.join(FAMILIES)}")
        self.settings = settings or load_settings()
        self._injected = dict(made)
        self._made = dict(made)

    def with_settings(self, settings: Settings, *, reload_families: tuple[str, ...] = ()) -> Engines:
        """A new `Engines` using `settings`, keeping hand-injected engines except for `reload_families`."""
        kept = {k: v for k, v in self._injected.items() if k not in reload_families}
        return Engines(settings, **kept)

    def check(self) -> None:
        """Fail at once, with the names there are, when the settings choose an engine that has no folder."""
        for family in FAMILIES:
            if family not in self._made:
                _must_exist(family, self.settings.engine(family))

    def _get(self, family: str) -> object:
        if family not in self._made:
            self._made[family] = load(family, self.settings)
        return self._made[family]

    @property
    def speech(self):
        return self._get("speech")

    @property
    def video(self):
        return self._get("video")

    @property
    def ocr(self):
        return self._get("ocr")

    @property
    def converter(self):
        return self._get("converter")

    @property
    def embeddings(self):
        return self._get("embeddings")

    @property
    def answers(self):
        return self._get("answers")

    @property
    def search_index(self):
        return self._get("search_index")

    @property
    def shrink(self):
        return self._get("shrink")

    @property
    def extractor(self):
        return self._get("extractor")


def configured() -> Engines:
    """The engines ffdrive.toml chooses, made once per process: what code uses when it is given no Engines."""
    global _configured
    with _configured_lock:
        if _configured is None:
            _configured = Engines()
        return _configured
