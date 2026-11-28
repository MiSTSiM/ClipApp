"""Post FX API surface: /api/fonts, /api/postfx, captioned media route.

The POST tests must never start a REAL render: the render holds
_pipeline_lock for the whole encode (30s+), starving every later job
(the upload tests wait on the same lock), and it mutates the shared
session. Patch the render entrypoint so the job completes instantly.
"""
import server as srv
from fastapi.testclient import TestClient

client = TestClient(srv.app)


def test_fonts_endpoint_shape():
    r = client.get("/api/fonts")
    assert r.status_code == 200
    fonts = r.json()["fonts"]
    assert isinstance(fonts, list) and len(fonts) > 0
    assert all(set(f) == {"name", "path"} for f in fonts)
    names = [f["name"] for f in fonts]
    assert any("Dortmund" in n for n in names) or any("Impact" in n for n in names)


def _patch_instant_postfx(monkeypatch):
    """Patch render_captioned_vertical so a POSTed postfx job completes
    instantly WITHOUT racing: the worker thread must actually observe the
    fake before the test (and its monkeypatch) ends, or it runs the real
    130MB render — holding _pipeline_lock for the whole suite."""
    import threading
    called = threading.Event()

    def fake(*a, **k):
        called.set()
        return "exports/vertical_9_16_captioned.mp4"

    monkeypatch.setattr(srv.core, "render_captioned_vertical", fake)
    return called


def test_postfx_requires_clip_or_starts_job(monkeypatch):
    called = _patch_instant_postfx(monkeypatch)
    r = client.post("/api/postfx", json={"title": "X", "captions": False})
    assert r.status_code in (200, 400)
    called.wait(timeout=10)


def test_postfx_body_defaults(monkeypatch):
    called = _patch_instant_postfx(monkeypatch)
    r = client.post("/api/postfx", json={})
    assert r.status_code in (200, 400)
    called.wait(timeout=10)
