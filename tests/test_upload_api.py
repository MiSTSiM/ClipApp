"""Upload endpoints + fan-out job (Task 4)."""
import time

import pytest


def _job_events(srv, jid):
    """All events of a job, skipping the None stream-termination sentinel."""
    return [e for e in list(srv._jobs[jid].events.queue) if e is not None]


def test_current_vertical_prefers_newest(tmp_path, monkeypatch):
    """Stale captioned file must not shadow the fresh plain export (C3)."""
    import os
    import server as srv
    import clipapp as core

    fake_exports = tmp_path / "exports"
    fake_exports.mkdir()
    cap = fake_exports / "vertical_9_16_captioned.mp4"
    plain = fake_exports / "vertical_9_16.mp4"
    cap.write_bytes(b"old")
    plain.write_bytes(b"new")
    # make plain strictly newer
    old = time.time() - 3600
    os.utime(cap, (old, old))
    monkeypatch.setattr(core, "EXPORTS", fake_exports)

    out = srv._current_vertical()
    assert (tmp_path / "exports" / "upload_snapshot.mp4").read_bytes() == b"new"
    os.remove(out)


def test_current_vertical_none_raises(tmp_path, monkeypatch):
    import server as srv
    import clipapp as core

    monkeypatch.setattr(core, "EXPORTS", tmp_path)
    with pytest.raises(RuntimeError, match="No rendered vertical"):
        srv._current_vertical()


def test_upload_status_and_tiktok_session(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import server as srv
    import uploader as up

    # Route creds I/O at a temp dir — never touch the real config/creds.json.
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)

    with TestClient(srv.app) as client:
        r = client.get("/api/uploads/status")
        assert r.status_code == 200
        assert set(r.json()["connected"].keys()) == {"youtube", "tiktok"}
        r2 = client.post("/api/uploads/tiktok_session",
                         json={"sessionid": "TESTSESS"})
        assert r2.json()["ok"] is True
        assert up.load_creds()["tiktok_sessionid"] == "TESTSESS"
        up.save_creds({})


def test_upload_job_fans_out(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import server as srv
    import uploader as up

    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    calls = []

    def fake_yt(*a, **k):
        calls.append(("yt", a, k))
        if k.get("progress"):
            k["progress"](1.0)
        return "vidid"

    def fake_tt(*a, **k):
        calls.append(("tt", a, k))
        if k.get("progress"):
            k["progress"](1.0)
        return {"ok": True}

    monkeypatch.setattr(up, "youtube_upload", fake_yt)
    monkeypatch.setattr(up, "tiktok_upload", fake_tt)

    with TestClient(srv.app) as client:
        r = client.post("/api/uploads", json={
            "platforms": ["youtube", "tiktok"], "title": "Hello",
            "description": "shared desc", "tags": ["clips"],
            "overrides": {"tiktok": {"description": "tt desc"}},
            "privacy": "unlisted"})
        jid = r.json()["job_id"]
        done = None
        for _ in range(60):
            evs = [e for e in _job_events(srv, jid) if e["type"] == "done"]
            if evs:
                done = evs[0]
                break
            time.sleep(0.1)
        assert done is not None, "upload job never finished"
        assert done["results"]["youtube"]["ok"] is True
        assert done["results"]["tiktok"]["ok"] is True
        assert done["results"]["youtube"]["id"] == "vidid"

    yt = next(c for c in calls if c[0] == "yt")
    tt = next(c for c in calls if c[0] == "tt")
    assert yt[1][1] == "Hello"                    # positional title
    assert yt[2]["privacy"] == "unlisted"
    assert yt[2]["tags"] == ["clips"]
    # tiktok description is positional (2nd arg) in _do_upload
    assert tt[1][1] == "tt desc" or tt[2].get("description") == "tt desc"


def test_upload_job_tiktok_draft_flag(tmp_path, monkeypatch):
    """tiktok_draft=True must reach uploader.tiktok_upload(draft=True)."""
    from fastapi.testclient import TestClient
    import server as srv
    import uploader as up

    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    calls = []

    def fake_tt(*a, **k):
        calls.append(k)
        if k.get("progress"):
            k["progress"](1.0)
        return {"ok": True}

    monkeypatch.setattr(up, "tiktok_upload", fake_tt)

    with TestClient(srv.app) as client:
        r = client.post("/api/uploads", json={
            "platforms": ["tiktok"], "title": "T",
            "description": "d", "tiktok_draft": True})
        jid = r.json()["job_id"]
        for _ in range(60):
            evs = [e for e in _job_events(srv, jid) if e["type"] == "done"]
            if evs:
                break
            time.sleep(0.1)
    assert calls and calls[0].get("draft") is True


def test_tiktok_upload_draft_swaps_selector(monkeypatch):
    """draft=True swaps the lib's post selector, restored afterwards."""
    import uploader as up
    from tiktok_uploader import config as tconfig

    orig = tconfig.selectors.upload.post
    holder = {}

    def fake_fn(**k):
        holder["selector"] = tconfig.selectors.upload.post
        return []

    monkeypatch.setattr(up, "_ensure_tiktok_fn", lambda: fake_fn)
    monkeypatch.setattr(up, "load_creds", lambda: {"tiktok_sessionid": "SESS"})
    monkeypatch.setattr(up, "enforce_title_limit", lambda p, t: t)
    up.tiktok_upload("video.mp4", "desc", draft=True)
    assert "Draft" in holder["selector"] or "draft" in holder["selector"]
    assert tconfig.selectors.upload.post == orig  # restored


def test_tiktok_upload_no_draft_keeps_selector(monkeypatch):
    import uploader as up
    from tiktok_uploader import config as tconfig

    orig = tconfig.selectors.upload.post
    holder = {}

    def fake_fn(**k):
        holder["selector"] = tconfig.selectors.upload.post
        return []

    monkeypatch.setattr(up, "_ensure_tiktok_fn", lambda: fake_fn)
    monkeypatch.setattr(up, "load_creds", lambda: {"tiktok_sessionid": "SESS"})
    monkeypatch.setattr(up, "enforce_title_limit", lambda p, t: t)
    up.tiktok_upload("video.mp4", "desc", draft=False)
    assert holder["selector"] == orig


def test_upload_job_all_fail_is_error(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import server as srv
    import uploader as up

    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)

    def boom(*a, **k):
        raise RuntimeError("nope")

    monkeypatch.setattr(up, "youtube_upload", boom)
    monkeypatch.setattr(up, "tiktok_upload", boom)

    with TestClient(srv.app) as client:
        r = client.post("/api/uploads", json={
            "platforms": ["youtube"], "title": "x"})
        jid = r.json()["job_id"]
        err = None
        for _ in range(60):
            evs = [e for e in _job_events(srv, jid) if e["type"] == "error"]
            if evs:
                err = evs[0]
                break
            time.sleep(0.1)
        assert err is not None
