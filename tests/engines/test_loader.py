"""The loader: builds the engine the settings name for each family, once, and fails at start for a name it lacks."""
import sys
import types

import pytest

import ffdrive.engines as engines
from ffdrive.core.settings import DEFAULT_ENGINES, Settings
from ffdrive.engines import FAMILIES, Engines, UnknownEngine, load


def test_the_families_are_the_eight_in_the_settings():
    assert FAMILIES == tuple(DEFAULT_ENGINES)


def test_an_unknown_engine_names_the_ones_there_are(monkeypatch):
    monkeypatch.setattr(engines, "available", lambda family: [DEFAULT_ENGINES[family]])
    with pytest.raises(UnknownEngine, match=f"^no video engine called nope; there are: {DEFAULT_ENGINES['video']}$"):
        Engines(Settings({**DEFAULT_ENGINES, "video": "nope"}, {})).check()


def test_an_engine_is_built_by_its_folders_create_with_its_options(monkeypatch):
    made = []
    fake = types.ModuleType("ffdrive.engines.video.fake")
    fake.create = lambda options: made.append(options) or object()
    monkeypatch.setitem(sys.modules, "ffdrive.engines.video.fake", fake)
    monkeypatch.setattr(engines, "available", lambda family: ["fake"])
    settings = Settings({**DEFAULT_ENGINES, "video": "fake"}, {"video": {"fake": {"rate": 4}}})
    load("video", settings)
    assert made == [{"rate": 4}]


def test_engines_made_by_hand_are_used_and_the_others_load_once(monkeypatch):
    loads = []
    monkeypatch.setattr(engines, "load", lambda family, settings: loads.append(family) or object())
    mine = object()
    built = Engines(Settings(dict(DEFAULT_ENGINES), {}), ocr=mine)
    assert built.ocr is mine
    first = built.video
    assert built.video is first and loads == ["video"]


def test_a_family_that_does_not_exist_cannot_be_made_by_hand():
    with pytest.raises(TypeError, match="no engine family called vidoe"):
        Engines(vidoe=object())


def test_code_given_no_engines_uses_the_configured_ones_made_once(monkeypatch):
    monkeypatch.setattr(engines, "_configured", None)
    first = engines.configured()
    assert isinstance(first, Engines) and engines.configured() is first
