"""Task 8: /api/calibrate_silence endpoint."""
import numpy as np
import pytest
from fastapi.testclient import TestClient

import server as srv
import clipapp as core


def test_calibrate_endpoint_applies_threshold(monkeypatch, tmp_path):
    src = tmp_path / "x.mp4"
    src.write_bytes(b"fake")
    monkeypatch.setattr(srv, "_session", {"raw_file": str(src)})
    monkeypatch.setattr(srv, "_settings", {**core.DEFAULT_SETTINGS})
    saved = {}
    monkeypatch.setattr(core, "save_settings", lambda s: saved.update(s))
    monkeypatch.setattr(core, "ensure_caption_audio", lambda p: "fake.wav")
    monkeypatch.setattr(core, "load_wav_16k_mono", lambda p: np.zeros(1600, dtype=np.float32))

    class FakeModel:
        def speech_timestamps(self, audio, return_probs=False, **kw):
            probs = [0.05] * 40 + [0.9] * 40
            return ([{"start": 0, "end": 1000}], probs) if return_probs else ([{"start": 0, "end": 1000}],)

    monkeypatch.setattr(core, "get_vad_model", lambda: FakeModel())

    c = TestClient(srv.app)
    r = c.post("/api/calibrate_silence")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert 0.1 < body["threshold"] < 0.85
    assert saved["vad_threshold"] == body["threshold"]


def test_calibrate_endpoint_no_clip(monkeypatch):
    monkeypatch.setattr(srv, "_session", {})
    c = TestClient(srv.app)
    r = c.post("/api/calibrate_silence")
    assert r.status_code == 200
    assert r.json()["ok"] is False
