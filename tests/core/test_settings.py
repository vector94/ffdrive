"""ffdrive.toml: which engine each family uses, and each engine's own options."""
import pytest

from ffdrive.core.settings import DEFAULT_ENGINES, Settings, load_settings, save_settings


def test_without_a_settings_file_every_family_uses_todays_engine(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FFDRIVE_SETTINGS", raising=False)
    assert load_settings().engines == DEFAULT_ENGINES
    assert DEFAULT_ENGINES == {"speech": "faster_whisper", "video": "stretches", "ocr": "tesseract",
                               "converter": "libreoffice", "embeddings": "embeddinggemma", "answers": "ollama",
                               "search_index": "opensearch", "shrink": "standard"}


def test_a_settings_file_chooses_an_engine_and_gives_it_its_options(tmp_path):
    (tmp_path / "s.toml").write_text('[engines]\nvideo = "stretches"\n\n[options.video.stretches]\nrate = 4\n')
    settings = load_settings(tmp_path / "s.toml")
    assert (settings.engine("video"), settings.engine("ocr")) == ("stretches", "tesseract")
    assert settings.options_for("video", "stretches") == {"rate": 4}
    assert settings.options_for("ocr", "tesseract") == {}


def test_the_file_ffdrive_settings_names_comes_first_then_the_one_in_the_current_folder(tmp_path, monkeypatch):
    (tmp_path / "ffdrive.toml").write_text('[engines]\nocr = "here"\n')
    (tmp_path / "other.toml").write_text('[engines]\nocr = "there"\n')
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FFDRIVE_SETTINGS", raising=False)
    assert load_settings().engine("ocr") == "here"
    monkeypatch.setenv("FFDRIVE_SETTINGS", str(tmp_path / "other.toml"))
    assert load_settings().engine("ocr") == "there"


def test_an_unknown_family_in_the_settings_is_refused(tmp_path):
    (tmp_path / "s.toml").write_text('[engines]\nvidoe = "sections"\n')
    with pytest.raises(ValueError, match="no engine family called vidoe; there are: answers, converter"):
        load_settings(tmp_path / "s.toml")


def test_an_option_can_be_set_without_touching_the_file(tmp_path):
    settings = Settings(dict(DEFAULT_ENGINES), {})
    changed = settings.with_option("speech", "faster_whisper", "model", "tiny.en")
    assert changed.options_for("speech", "faster_whisper") == {"model": "tiny.en"}
    assert settings.options_for("speech", "faster_whisper") == {}  # the settings themselves stay as they were


def test_save_settings_roundtrips_engines_and_typed_options_atomically(tmp_path):
    target = tmp_path / "conf" / "ffdrive.toml"
    base = Settings(dict(DEFAULT_ENGINES), {"speech": {"faster_whisper": {"model": "small.en"}}})
    updated = (
        base.with_engine("video", "sections")
        .with_engine_options(
            "video",
            "sections",
            {
                "timeline_fps": 4.0,
                "timeline_width": 960,
                "min_stretch_s": 2.5,
                "min_subhold_s": 1.5,
                "occlusion_bridge_s": 5.0,
                "merge_builds": False,
            },
        )
    )
    assert save_settings(updated, target) == target
    assert list(target.parent.glob(".ffdrive_settings_*.toml")) == []

    reloaded = load_settings(target)
    assert reloaded.engine("video") == "sections"
    assert reloaded.options_for("speech", "faster_whisper") == {"model": "small.en"}
    opts = reloaded.options_for("video", "sections")
    assert opts == {
        "timeline_fps": 4.0,
        "timeline_width": 960,
        "min_stretch_s": 2.5,
        "min_subhold_s": 1.5,
        "occlusion_bridge_s": 5.0,
        "merge_builds": False,
    }
    assert isinstance(opts["timeline_width"], int) and not isinstance(opts["timeline_width"], bool)
    assert isinstance(opts["merge_builds"], bool)

    with pytest.raises(ValueError, match="no engine family called bogus"):
        base.with_engine("bogus", "x")
    with pytest.raises(ValueError, match="TOML float must be finite"):
        save_settings(base.with_option("video", "sections", "timeline_fps", float("nan")), target)
