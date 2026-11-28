"""Corrupt working-file detection gives a clear recovery message."""
import pytest

import server as srv
import clipapp as core


def test_validate_input_corrupt(monkeypatch, tmp_path):
    bad = tmp_path / "input_clip.mp4"
    bad.write_bytes(b"0" * 4096)
    monkeypatch.setattr(core, "probe_video_dims", lambda p: (0, 0))
    with pytest.raises(ValueError) as e:
        srv._validate_input_file(str(bad))
    assert "corrupt" in str(e.value)
    assert "Recent clips" in str(e.value)


def test_validate_input_ok(monkeypatch, tmp_path):
    good = tmp_path / "input_clip.mp4"
    good.write_bytes(b"0" * 4096)
    monkeypatch.setattr(core, "probe_video_dims", lambda p: (1920, 1080))
    srv._validate_input_file(str(good))  # must not raise


def test_rerender_corrupt_gives_clear_error(monkeypatch, tmp_path):
    bad = tmp_path / "input_clip.mp4"
    bad.write_bytes(b"0" * 4096)
    monkeypatch.setattr(core, "probe_video_dims", lambda p: (0, 0))
    old = srv._session.get("raw_file")
    srv._session["raw_file"] = str(bad)
    try:
        with pytest.raises(ValueError) as e:
            srv._do_rerender(type("J", (), {"id": "t"})())
        assert "corrupt" in str(e.value)
    finally:
        srv._session["raw_file"] = old
