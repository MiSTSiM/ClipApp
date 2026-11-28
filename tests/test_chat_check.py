"""Post-render chat-clip check."""
import clipapp as core


def test_chat_check_missing_file_returns_none():
    assert core.check_vertical_chat_clip("nope.mp4", "420:480:0:600", 1920, 1080) is None


def test_chat_check_disabled(tmp_path, monkeypatch):
    # A garbage file: with the check enabled it would try ffmpeg; disabled must
    # return None without touching it.
    p = tmp_path / "v.mp4"
    p.write_bytes(b"not a video")
    real_settings = dict(core.DEFAULT_SETTINGS)
    core.DEFAULT_SETTINGS["chat_check_enabled"] = False
    try:
        assert core.check_vertical_chat_clip(str(p), "420:480:0:600", 1920, 1080) is None
    finally:
        core.DEFAULT_SETTINGS.clear()
        core.DEFAULT_SETTINGS.update(real_settings)


def test_chat_check_wrong_dims_returns_none(tmp_path, monkeypatch):
    p = tmp_path / "v.mp4"
    p.write_bytes(b"fake")  # probe stubs decide dims; file content irrelevant
    monkeypatch.setattr(core, "probe_video_dims", lambda q: (720, 1280))
    monkeypatch.setattr(core, "probe_duration", lambda q: 10.0)
    monkeypatch.setattr(core, "load_settings", lambda: {**core.DEFAULT_SETTINGS})
    assert core.check_vertical_chat_clip(str(p), "420:480:0:600", 1920, 1080) is None
