"""Efficiency audit fixes for the VOD finder (F1-F4)."""
import json
from pathlib import Path

import pytest

import vodfinder as vf


@pytest.fixture()
def cache_env(tmp_path, monkeypatch):
    monkeypatch.setattr(vf, "CACHE", tmp_path)
    return tmp_path


def test_download_section_caches_chunk_for_thumbs(cache_env, monkeypatch):
    """F1: the downloaded section must ALSO land in the VOD cache as a chunk
    (with meta spans) so grab_frame() can serve timestamp-exact hover frames."""
    vid = "abc123"
    calls = []

    def fake_run(cmd, timeout=0):
        calls.append(cmd)
        # pretend yt-dlp wrote the part file
        out = [c for c in cmd if str(c).endswith("input_clip.part.mp4")]
        if out:
            Path(out[0]).write_bytes(b"0" * 4096)
        # pretend ffmpeg wrote the grabbed frame
        outs = [c for c in cmd if str(c).endswith(".jpg")]
        if outs:
            Path(outs[0]).write_bytes(b"\xff\xd8fake")
        class R:
            returncode = 0
            stdout = ""
            stderr = ""
        return R()

    monkeypatch.setattr(vf.core, "_run", fake_run)
    dest = vf.download_section("https://youtu.be/abc123", 600.0, 900.0)

    cache = vf._cache_dir(vid)
    chunks = sorted(cache.glob("chunk_*.mp4"))
    assert chunks, "chunk copy missing from the VOD cache"
    meta = json.loads((cache / "chunk_meta.json").read_text())
    assert any(
        abs(s["start"] - 600.0) < 1.0 and abs(s["end"] - 900.0) < 1.0 for s in meta
    ), f"span not recorded: {meta}"
    # and grab_frame now works against that chunk
    out = cache / "frame.jpg"
    vf.grab_frame(vid, 700.0, out)  # would raise FileNotFoundError before the fix
    assert out.exists()


def test_scan_uses_url_index_and_skips_probe_when_cached(cache_env, monkeypatch):
    """F3: a cached URL must not pay the yt-dlp probe roundtrip."""
    vid = "cached1"
    info = {"id": vid, "title": "T", "duration": 3600.0, "uploader": "u",
            "url": "https://youtu.be/cached1"}
    vf.save_result(vid, {"version": vf.ANALYSIS_VERSION, "video": info,
                         "moments": [], "windows": 1, "failures": 0,
                         "model": vf.FINDER_MODEL, "analyzed_at": 1.0})
    vf.save_transcript(vid, {"video": info, "fetched_at": 1.0,
                             "lines": [{"start": 0.0, "end": 1.0, "text": "hi"}]})
    probed = []

    def fake_probe(url):
        probed.append(url)
        raise AssertionError("probe_video must not run for a cached URL")

    monkeypatch.setattr(vf, "probe_video", fake_probe)
    res = vf.scan("https://youtu.be/cached1")
    assert res["cached"] is True
    assert res["video"]["id"] == vid


def test_windows_slices_with_bisect(cache_env):
    """F4: _windows must not rescan all lines per window (perf), same output."""
    lines = [{"start": float(i) * 1.0, "end": float(i) * 1.0 + 0.9, "text": f"l{i}"}
             for i in range(1200)]
    w = vf._windows(lines)
    assert w, "no windows"
    flat = [i for ids in w for i in ids]
    # overlap windows intentionally repeat ids across windows; each window's
    # slice must be contiguous and coverage must span every line
    for ids in w:
        assert ids == list(range(ids[0], ids[0] + len(ids))), f"gap in window: {ids[:5]}…"
    assert min(flat) == 0 and max(flat) == 1199


def test_scan_parallel_windows_preserve_order(cache_env, monkeypatch):
    """F2: window analysis runs concurrently but moments stay deterministic."""
    lines = [{"start": float(i), "end": float(i) + 0.9, "text": f"line {i}"}
             for i in range(600)]
    vf.save_transcript("parvid", {"video": {"id": "parvid", "url": "u"},
                                  "fetched_at": 1.0, "lines": lines})
    seen = []

    def fake_ollama(messages):
        # embed the window marker so we can attribute the call
        content = messages[-1]["content"]
        first_id = int(content.split("\n[")[1].split("]")[0])
        seen.append(first_id)
        return {"moments": [{"start_id": first_id, "end_id": min(first_id + 11, 599),
                             "title": f"m{first_id}", "reason": "r", "score": 60}]}

    monkeypatch.setattr(vf, "_ollama_json", fake_ollama)
    monkeypatch.setattr(vf, "probe_video",
                        lambda url: {"id": "parvid", "title": "T", "duration": 600.0,
                                     "uploader": "u", "url": url})
    monkeypatch.setattr(vf, "MAX_WORKERS", 4, raising=False)
    res = vf.scan("https://youtu.be/parvid")
    assert len(seen) == len(set(seen)), "a window was analyzed twice"
    assert res["moments"], "no moments produced"
    starts = [m["start"] for m in res["moments"]]
    assert starts == sorted(starts), "moments out of order"
