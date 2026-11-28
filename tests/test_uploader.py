"""Uploader module: credential store + title limits (Task 1)."""
import pytest


def test_creds_roundtrip(tmp_path, monkeypatch):
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    assert up.load_creds() == {}
    up.save_creds({"tiktok_sessionid": "abc123"})
    assert up.load_creds() == {"tiktok_sessionid": "abc123"}


def test_creds_status(tmp_path, monkeypatch):
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    assert up.creds_status() == {"youtube": False, "tiktok": False}
    up.save_creds({"tiktok_sessionid": "s"})
    (tmp_path / "token.json").write_text("{}", encoding="utf-8")
    assert up.creds_status() == {"youtube": True, "tiktok": True}


def test_title_length_limit():
    import uploader as up
    assert up.enforce_title_limit("youtube", "x" * 100) == "x" * 100
    with pytest.raises(ValueError, match="100"):
        up.enforce_title_limit("youtube", "x" * 101)
    assert up.enforce_title_limit("tiktok", "x" * 2200) == "x" * 2200
    with pytest.raises(ValueError, match="2200"):
        up.enforce_title_limit("tiktok", "x" * 2201)
