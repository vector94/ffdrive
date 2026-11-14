"""The Settings page's video options, read from and written to ffdrive.toml, without the app or its database."""

from ffdrive.core.settings import load_settings
from ffdrive.web.video_settings import GingerOptions, VideoSettingsBody, _to_reply, _toml_tables, _with_page_options


def test_gingers_attention_is_on_unless_ffdrive_toml_turns_it_off(tmp_path):
    path = tmp_path / "ffdrive.toml"
    path.write_text('[engines]\nvideo = "ginger"\n', encoding="utf-8")
    assert _to_reply(load_settings(path)).ginger.use_attention is True
    path.write_text('[engines]\nvideo = "ginger"\n\n[options.video.ginger]\nuse_attention = false\n', encoding="utf-8")
    assert _to_reply(load_settings(path)).ginger.use_attention is False


def test_saving_the_page_writes_attention_and_keeps_the_options_it_does_not_show(tmp_path):
    path = tmp_path / "ffdrive.toml"
    path.write_text('[engines]\nvideo = "ginger"\n\n[options.video.pepper]\nwritten_by_hand = "kept"\n', encoding="utf-8")
    body = VideoSettingsBody(video_engine="ginger", ginger=GingerOptions(use_attention=False, merge_builds=False))
    reply = _to_reply(load_settings(path))
    assert [e.name for e in reply.engines] == ["mint", "ginger", "saffron"]
    saved = _with_page_options(load_settings(path), _toml_tables(body))
    assert saved.options_for("video", "ginger")["use_attention"] is False
    assert saved.options_for("video", "ginger")["merge_builds"] is False
    assert saved.options_for("video", "pepper") == {"written_by_hand": "kept"}
