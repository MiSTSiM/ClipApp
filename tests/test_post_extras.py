"""Task 3: Private privacy option, suggested tags, default description."""
import clipapp as core
import pytest


def test_youtube_privacy_private_accepted(tmp_path, monkeypatch):
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    v = tmp_path / "v.mp4"
    v.write_bytes(b"x")  # real file so the existence check passes
    # minimal fake token + client_secret so auth passes
    (tmp_path / "token.json").write_text('{"token": "x"}')
    (tmp_path / "client_secret.json").write_text('{"installed": {}}')
    captured = {}

    class Status:
        def progress(self):
            return 1.0

    class ChunkResp:
        status = Status()

    class FakeResp(dict):
        pass

    def fake_next_chunk(num_retries=0):
        return ChunkResp(), FakeResp(id="abc123")

    class FakeVideos:
        def insert(self, **kw):
            captured["body"] = kw.get("body")
            return type("Req", (), {"next_chunk": staticmethod(fake_next_chunk)})()

    class FakeYT:
        def videos(self):
            return FakeVideos()

    monkeypatch.setattr(up, "_youtube_client", lambda: FakeYT())
    out = up.youtube_upload(str(v), "t", description="d",
                            tags=["a"], privacy="private")
    assert captured["body"]["status"]["privacyStatus"] == "private"
    assert out == "abc123"


def test_youtube_privacy_invalid_rejected():
    import uploader as up
    with pytest.raises(ValueError, match="privacy"):
        up.enforce_privacy("friends")


def test_suggest_tags_from_lines():
    lines = [
        {"start": 0.0, "end": 1.0, "text": "Poggers moment poggers"},
        {"start": 1.0, "end": 2.0, "text": "MiST_aol strikes again"},
        {"start": 2.0, "end": 3.0, "text": "that clip was insane"},
        {"start": 3.0, "end": 4.0, "text": "the the the"},
    ]
    tags = core.suggest_tags(lines, limit=6)
    assert len(tags) <= 6
    assert "the" not in [t.lower() for t in tags]      # stopword
    assert "was" not in [t.lower() for t in tags]
    assert any("poggers" in t.lower() for t in tags)   # repeated + capitalized
    assert all(not t.startswith("#") for t in tags)
    assert all(len(t) <= 30 for t in tags)


def test_suggest_tags_empty():
    assert core.suggest_tags([], limit=6) == []


def test_default_description_template():
    assert core.DEFAULT_SETTINGS["upload_description_default"] == (
        "Live soon\nHere:  @MiST_aol  \nAnd Here: https://www.twitch.tv/mist_aol")


def test_save_description_default(tmp_path, monkeypatch):
    # saveDefaults path persists the description template
    monkeypatch.setattr(core, "SETTINGS_FILE", tmp_path / "settings.json")
    s = core.load_settings()
    s["upload_description_default"] = "my template"
    core.save_settings(s)
    s2 = core.load_settings()
    assert s2["upload_description_default"] == "my template"
