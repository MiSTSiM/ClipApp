"""Task 3: clip library — snapshot, list, restore."""
import json
import os
import pytest
from fastapi.testclient import TestClient

import server as srv
import clipapp as core


@pytest.fixture()
def lib_env(monkeypatch, tmp_path):
    lib = tmp_path / "library.json"
    monkeypatch.setattr(srv, "_LIBRARY_PATH", lib)
    monkeypatch.setattr(srv, "_session", {})
    monkeypatch.setattr(srv, "_settings", {**core.DEFAULT_SETTINGS})
    return lib


def test_library_snapshot_on_process(monkeypatch, tmp_path, lib_env):
    # minimal _do_process is heavy; test the snapshot helper directly
    entry = srv._library_snapshot_entry("https://clips.twitch.tv/x", "note")
    assert entry["url"] == "https://clips.twitch.tv/x"
    assert "ts" in entry and "settings" in entry
    srv._library_append(entry)
    data = json.loads(lib_env.read_text(encoding="utf-8"))
    assert len(data) == 1


def test_library_caps_at_12(monkeypatch, lib_env):
    for i in range(15):
        srv._library_append({"ts": i, "url": f"u{i}", "settings": {}})
    data = json.loads(lib_env.read_text(encoding="utf-8"))
    assert len(data) == 12
    urls = [d["url"] for d in data]
    assert "u14" in urls  # newest kept
    assert "u2" not in urls  # oldest dropped


def test_library_api_roundtrip(monkeypatch, tmp_path, lib_env):
    src = tmp_path / "input_clip.mp4"
    src.write_bytes(b"v")
    srv._library_append({"ts": 1, "url": "u1", "input": str(src),
                         "settings": {"gameplay_zoom": 1.5}, "status": "ok"})

    monkeypatch.setattr(srv, "_session", {})
    c = TestClient(srv.app)
    r = c.get("/api/library")
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 1 and items[0]["url"] == "u1"

    # load restores settings + input path
    r2 = c.post("/api/library/load", json={"index": 0})
    assert r2.status_code == 200
    assert r2.json()["ok"] is True
    assert srv._settings["gameplay_zoom"] == 1.5


def test_library_load_missing_file(monkeypatch, tmp_path, lib_env):
    lib_env.write_text(json.dumps([{"input": str(tmp_path / "gone.mp4"), "url": "u"}]))
    with TestClient(srv.app) as client:
        r = client.post("/api/library/load", json={"index": 0})
        assert r.status_code == 200
        assert r.json()["ok"] is False
        assert "gone" in r.json()["error"]


def test_library_snapshot_copies_source(monkeypatch, tmp_path, lib_env):
    """Snapshots must store a private copy, not alias the working file."""
    src = tmp_path / "input_clip.mp4"
    src.write_bytes(b"x" * 1024)
    real_session = {"raw_file": str(src)}
    monkeypatch.setattr(srv, "_session", real_session)
    # Point the library dir into tmp_path
    fake_dl = tmp_path / "downloads"
    fake_dl.mkdir(exist_ok=True)
    monkeypatch.setattr(srv.core, "DOWNLOADS", fake_dl)

    entry = srv._library_snapshot_entry("http://x", "Done.")
    assert entry["input"] != str(src)          # private copy, not an alias
    assert os.path.exists(entry["input"])
    assert os.path.getsize(entry["input"]) == 1024
    # The copy lives in downloads/library/
    assert str(fake_dl / "library") in entry["input"]


def test_library_load_same_file_no_crash(monkeypatch, tmp_path, lib_env):
    """library_load must tolerate the snapshot source being the working file."""
    import shutil as _shutil
    src = tmp_path / "input_clip.mp4"
    src.write_bytes(b"y" * 512)
    fake_dl = tmp_path / "downloads"
    fake_dl.mkdir(exist_ok=True)
    monkeypatch.setattr(srv.core, "DOWNLOADS", fake_dl)
    monkeypatch.setattr(srv.core, "save_settings", lambda s: None)
    monkeypatch.setattr(srv.core, "_render_pipeline", lambda *a, **k: (None, None, "trim"))
    lib_env.write_text(json.dumps([{"input": str(src), "url": "u", "settings": {}}]))
    with TestClient(srv.app) as client:
        r = client.post("/api/library/load", json={"index": 0})
        assert r.status_code == 200
    srv._library_append({"ts": 1, "url": "u1",
                         "input": str(tmp_path / "gone.mp4"), "settings": {}})
    c = TestClient(srv.app)
    r = c.post("/api/library/load", json={"index": 0})
    assert r.status_code == 200
    assert r.json()["ok"] is False
    assert "gone" in r.json()["error"].lower()
