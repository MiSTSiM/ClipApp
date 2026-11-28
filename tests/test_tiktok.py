"""TikTok upload via tiktok-uploader sessionid auth (Task 3)."""
import pytest


def test_tiktok_requires_sessionid(tmp_path, monkeypatch):
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    (tmp_path / "v.mp4").write_bytes(b"x")
    with pytest.raises(RuntimeError, match="sessionid"):
        up.tiktok_upload(str(tmp_path / "v.mp4"), "d")


def test_tiktok_upload_calls_library(tmp_path, monkeypatch):
    import uploader as up
    captured = {}

    def fake_upload(**kw):
        captured.update(kw)
        return []

    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    up.save_creds({"tiktok_sessionid": "SESS123"})
    monkeypatch.setattr(up, "_tiktok_upload_fn", fake_upload)
    (tmp_path / "v.mp4").write_bytes(b"x")
    up.tiktok_upload(str(tmp_path / "v.mp4"), "desc")
    assert captured["sessionid"] == "SESS123"
    assert captured["headless"] is True
    assert captured["filename"] == str(tmp_path / "v.mp4")
    assert captured["description"] == "desc"


def test_tiktok_error_hides_sessionid(tmp_path, monkeypatch):
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    up.save_creds({"tiktok_sessionid": "SESS123"})

    def boom(**kw):
        raise Exception("playwright died SESS123")

    monkeypatch.setattr(up, "_tiktok_upload_fn", boom)
    (tmp_path / "v.mp4").write_bytes(b"x")
    with pytest.raises(RuntimeError, match="TikTok upload failed") as ei:
        up.tiktok_upload(str(tmp_path / "v.mp4"), "d")
    assert "SESS123" not in str(ei.value)


def test_tiktok_error_hides_urlencoded_sessionid(tmp_path, monkeypatch):
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    up.save_creds({"tiktok_sessionid": "SESS%2B123"})

    def boom(**kw):
        # library echoes the percent-encoded cookie value
        raise Exception("cookie SESS%252B123 rejected")

    monkeypatch.setattr(up, "_tiktok_upload_fn", boom)
    (tmp_path / "v.mp4").write_bytes(b"x")
    with pytest.raises(RuntimeError) as ei:
        up.tiktok_upload(str(tmp_path / "v.mp4"), "d")
    assert "SESS" not in str(ei.value)


def test_tiktok_valueerror_from_library_scrubbed(tmp_path, monkeypatch):
    """Library ValueErrors (e.g. pydantic ValidationError) must be scrubbed too."""
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    up.save_creds({"tiktok_sessionid": "SESS123"})

    def boom(**kw):
        raise ValueError("bad field SESS123")

    monkeypatch.setattr(up, "_tiktok_upload_fn", boom)
    (tmp_path / "v.mp4").write_bytes(b"x")
    with pytest.raises(RuntimeError) as ei:
        up.tiktok_upload(str(tmp_path / "v.mp4"), "d")
    assert "SESS123" not in str(ei.value)


def test_tiktok_description_limit(tmp_path, monkeypatch):
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    up.save_creds({"tiktok_sessionid": "s"})
    (tmp_path / "v.mp4").write_bytes(b"x")
    with pytest.raises(ValueError, match="2200"):
        up.tiktok_upload(str(tmp_path / "v.mp4"), "x" * 2201)


def test_tiktok_tags_appended_as_hashtags(tmp_path, monkeypatch):
    import uploader as up
    captured = {}

    def fake_upload(**kw):
        captured.update(kw)
        return []

    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    up.save_creds({"tiktok_sessionid": "s"})
    monkeypatch.setattr(up, "_tiktok_upload_fn", fake_upload)
    (tmp_path / "v.mp4").write_bytes(b"x")
    up.tiktok_upload(str(tmp_path / "v.mp4"), "my desc", tags=["clips", "funny"])
    assert "#clips #funny" in captured["description"]
