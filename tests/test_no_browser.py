"""Regression: starting the server (lifespan) must never open a browser.

Tests and diagnostics import server.py and start the app with TestClient;
the old opt-out constant (now CLIPAPP_BROWSER) meant every test run popped Firefox.
Auto-open is now opt-in via CLIPAPP_BROWSER=1 (run.bat browser mode only).
"""
import os


def test_lifespan_does_not_open_browser(monkeypatch):
    import server as srv

    opened = []
    monkeypatch.setattr(srv.os.environ, "get", lambda k, d=None: None)
    monkeypatch.setattr(srv.webbrowser, "open", lambda url: opened.append(url))

    from fastapi.testclient import TestClient
    with TestClient(srv.app):
        import time
        time.sleep(1.8)  # the old timer fired at 1.5s
    assert opened == [], f"browser was opened: {opened}"
