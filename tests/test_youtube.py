"""YouTube upload via Data API v3 (Task 2)."""
import pytest


def test_youtube_upload_requires_auth(tmp_path, monkeypatch):
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    (tmp_path / "v.mp4").write_bytes(b"x")
    with pytest.raises(RuntimeError, match="Connect YouTube"):
        up.youtube_upload(str(tmp_path / "v.mp4"), "t")


def test_youtube_upload_chunks_and_body(tmp_path, monkeypatch):
    # Fake google client: capture body + drive the resumable chunk loop.
    import uploader as up

    captured = {}

    class FakeReq:
        def next_chunk(self, num_retries=0):
            return None, {"id": "vid123"}

    req = FakeReq()

    class FakeVideos:
        def insert(self, part, body, media_body, fields):
            captured.update(body=body, media=media_body, fields=fields)
            return req

    class FakeYT:
        def videos(self):
            return FakeVideos()

    monkeypatch.setattr(up, "_youtube_client", lambda: FakeYT())
    (tmp_path / "v.mp4").write_bytes(b"x" * 1000)
    vid = up.youtube_upload(str(tmp_path / "v.mp4"), "T", privacy="unlisted",
                            progress=lambda f: captured.setdefault("p", f))
    assert vid == "vid123"
    assert captured["body"]["snippet"]["title"] == "T"
    assert captured["body"]["status"]["privacyStatus"] == "unlisted"
    assert callable(captured["media"].resumable)  # MediaFileUpload API
    assert captured["media"].chunksize() == 8 * 1024 * 1024
    assert captured["p"] == 1.0


def test_youtube_title_limit_enforced(tmp_path, monkeypatch):
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    (tmp_path / "v.mp4").write_bytes(b"x")
    with pytest.raises(ValueError, match="100"):
        up.youtube_upload(str(tmp_path / "v.mp4"), "x" * 101)
