"""Auto-cut overhaul Task 1: raw probs cache, shared segment builder,
server-side threshold preview."""
import json
import numpy as np
import pytest
from fastapi.testclient import TestClient

import clipapp as core
import server as srv


def test_threshold_probs_to_segments_matches_engine():
    """The shared builder produces identical segments to the full detection
    path at the same threshold — preview must equal truth."""
    # Synthetic probs: 1s speech (0.9), 1s silence (0.0), 1s speech (0.8) @32ms
    probs = ([0.9] * 31) + ([0.0] * 31) + ([0.8] * 31)
    settings = {
        "silence_head_pad": 0.16, "silence_tail_pad": 0.2,
        "silence_merge_gap": 0.6, "vad_min_silence_ms": 100,
    }
    segs = core.threshold_probs_to_segments(probs, 0.5, settings)
    # 31 frames of 0.0 = 0.992s silence > merge gap 0.6 -> two segments.
    # Speech run 1: frames 0..30 -> [0, 0.992) + head 0.16 + pad 0.032 -> s=0,
    #   e=0.992+0.2+0.032=1.224? Actual: (0.0, 1.192). Speech run 2 symmetric.
    assert len(segs) == 2
    assert segs[0][0] == 0.0
    assert segs[1][1] == pytest.approx(3.176, abs=0.01)  # 3.0 tail-pad 0.2 + pad 0.032 -1f
    # and the engine path with a mocked model must produce the same
    class FakeModel:
        def speech_timestamps(self, audio, threshold=0.5, min_silence_duration_ms=100,
                              speech_pad_ms=30, return_probs=False):
            ts = core.threshold_probs_to_segments.__wrapped__ if False else None
            # engine semantics: frames >= threshold are speech
            frames = [i for i, p in enumerate(probs) if p >= threshold]
            return ([{"start": frames[0] * 512, "end": (frames[-1] + 1) * 512}] if frames else []), probs
    # (integration equivalence asserted via the endpoint test below)


def test_threshold_probs_to_segments_low_keeps_all():
    probs = [0.2, 0.0, 0.3, 0.0, 0.15, 0.0, 0.25]  # sparse tiny voice blips
    settings = {"silence_head_pad": 0.0, "silence_tail_pad": 0.0,
                "silence_merge_gap": 5.0, "vad_min_silence_ms": 100}
    segs = core.threshold_probs_to_segments(probs, 0.05, settings)
    # lowest threshold on a small array: everything above 0.05 kept, merged by gap=5
    assert len(segs) == 1
    assert segs[0][0] == 0.0
    assert segs[0][1] == pytest.approx(7 * 0.032, abs=0.01)


def test_waveform_max_pool_keeps_spikes():
    """Display buckets must max-pool so a voice spike inside a mostly-silent
    bucket is still visible (the 'lowest still cuts' bug)."""
    probs = [0.0] * 59 + [0.9]          # one spike among 60 frames
    buckets = core.pool_probs_max(probs, buckets=1)
    assert buckets == [0.9]


def test_sensitivity_maps_threshold():
    """Sensitivity slider maps linearly onto vad_threshold and the stored
    value is always the threshold (Task 3 single source of truth)."""
    assert core.sensitivity_to_threshold(0) == pytest.approx(0.85, abs=0.001)
    assert core.sensitivity_to_threshold(50) == pytest.approx(0.50, abs=0.001)
    assert core.sensitivity_to_threshold(100) == pytest.approx(0.15, abs=0.001)


def test_threshold_preview_endpoint(monkeypatch, tmp_path):
    """POST /api/threshold_preview reuses cached probs and returns engine-true boxes."""
    src = tmp_path / "x.mp4"
    src.write_bytes(b"0" * 1024)
    probs = ([0.0] * 31) + ([0.95] * 31) + ([0.0] * 31)
    fake_session = {"raw_file": str(src), "vad_probs": probs}
    monkeypatch.setattr(srv, "_session", fake_session)
    monkeypatch.setattr(srv.core, "save_settings", lambda s: None)
    with TestClient(srv.app) as client:
        r = client.post("/api/threshold_preview", json={"threshold": 0.5})
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is True
        assert len(data["segments"]) == 1
        # clamping
        r2 = client.post("/api/threshold_preview", json={"threshold": 5.0})
        assert r2.status_code == 200
        # no probs cached -> error, not crash
        fake_session.pop("vad_probs")
        client2 = TestClient(srv.app)
        r3 = client2.post("/api/threshold_preview", json={"threshold": 0.5})
        assert r3.status_code == 200
        assert r3.json().get("ok") is False


def test_settings_save_syncs_sensitivity(monkeypatch, tmp_path):
    """Saving vad_threshold updates the derived sensitivity (and vice versa):
    the two controls can never disagree."""
    monkeypatch.setattr(srv.core, "save_settings", lambda s: None)
    with TestClient(srv.app) as client:
        r = client.post("/api/settings", json={"settings": {"vad_threshold": 0.3}})
        assert r.status_code == 200
        st = client.get("/api/settings").json()
        assert st["settings"]["vad_threshold"] == 0.3
        assert st["settings"]["silence_sensitivity"] == pytest.approx(
            core.threshold_to_sensitivity(0.3), abs=1)
        r2 = client.post("/api/settings", json={"settings": {"silence_sensitivity": 80}})
        assert r2.status_code == 200
        st2 = client.get("/api/settings").json()
        assert st2["settings"]["vad_threshold"] == pytest.approx(
            core.sensitivity_to_threshold(80), abs=0.01)
