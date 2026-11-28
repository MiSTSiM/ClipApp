"""Task 6: speech-density badge + hover thumbnails for VOD moments."""
import pytest

import vodfinder as vf


def test_speech_density_computed():
    lines = [
        {"start": 0.0, "end": 1.0, "text": "a"},
        {"start": 1.2, "end": 2.2, "text": "b"},
        {"start": 5.0, "end": 6.0, "text": "c"},   # outside moment
    ]
    moments = [{
        "start": 0.0, "end": 2.4, "duration": 2.4,
        "start_line": 0, "end_line": 1, "title": "t", "score": 50,
    }]
    out = vf.add_speech_density(moments, lines)
    # 2 lines / 2.4s = 0.83 lines/sec
    assert abs(out[0]["speech_density"] - round(2 / 2.4, 2)) < 0.01


def test_speech_density_zero_duration_safe():
    moments = [{"start": 0.0, "end": 0.0, "duration": 0.0,
                "start_line": 0, "end_line": 0}]
    out = vf.add_speech_density(moments, [])
    assert out[0]["speech_density"] == 0.0


def test_vod_thumb_endpoint(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import server as srv
    import clipapp as core

    monkeypatch.setattr(srv, "_session", {"vod_video_id": "vid123"})
    monkeypatch.setattr(vf, "_cache_dir", lambda vid: tmp_path)

    # Pretend the frame exists after grab
    def fake_grab(vid, t, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"pngdata")

    monkeypatch.setattr(vf, "grab_frame", fake_grab)
    c = TestClient(srv.app)
    r = c.get("/api/vod_thumb", params={"video_id": "vid123", "t": 12.5})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/")
