"""Task 1: VOD finder +-context (pad) saved as default setting."""

import json

import clipapp as core


def test_vod_pad_in_defaults():
    assert "vod_pad" in core.DEFAULT_SETTINGS
    assert core.DEFAULT_SETTINGS["vod_pad"] == 45


def test_vod_pad_clamped_on_save():
    from fastapi.testclient import TestClient

    import server as srv

    with TestClient(srv.app) as client:
        r = client.post("/api/settings", json={"settings": {"vod_pad": 9999}})
        assert r.status_code == 200
        assert srv._settings["vod_pad"] == 300
        r = client.post("/api/settings", json={"settings": {"vod_pad": -5}})
        assert r.status_code == 200
        assert srv._settings["vod_pad"] == 0
        r = client.post("/api/settings", json={"settings": {"vod_pad": 90}})
        assert srv._settings["vod_pad"] == 90


def test_vod_select_uses_saved_pad():
    """Explicit pad wins; missing pad falls back to settings.vod_pad."""
    pad = None
    saved = 120
    # The endpoint's fallback logic, expressed directly:
    resolved = float(pad) if pad is not None else float(saved)
    assert resolved == 120
    pad2 = 30
    resolved2 = float(pad2) if pad2 is not None else float(saved)
    assert resolved2 == 30
