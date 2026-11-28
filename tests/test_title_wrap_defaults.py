"""Tests: independent title size, pixel-aware caption wrapping, defaults save."""
import clipapp as core


# --- title size independent of captions -------------------------------------

def test_build_overlay_chain_uses_independent_title_size():
    s = {"overlay_fontsize_title": 72, "overlay_fontsize_caption": 30}
    font = core.escape_fontfile(core.resolve_font(""))
    chain = core.build_overlay_chain(font, "Big", [(1.0, 2.0, "cap")], s, False)
    title_part = chain.split("drawtext=")[1]
    assert "fontsize=72" in title_part
    cap_part = chain.split("drawtext=")[2]
    assert "fontsize=30" in cap_part


# --- pixel-aware wrapping ----------------------------------------------------

def _approx_w(text: str, fontsize: int) -> float:
    """Mirror of the estimator used by wrap_caption_pixels (avg glyph ~0.58em)."""
    return len(text) * fontsize * 0.58


def test_wrap_caption_pixels_small_size_two_lines():
    # 34px on 1000px usable width: ~50 chars fit per line
    out = core.wrap_caption_pixels("the quick brown fox jumps over the lazy dog", 34, 1000)
    lines = out.split("\n")
    assert 1 <= len(lines) <= 3
    for ln in lines:
        assert _approx_w(ln, 34) <= 1000


def test_wrap_caption_pixels_huge_size_wraps_more():
    # 80px: only ~21 chars fit per line -> long text needs 3 lines
    out = core.wrap_caption_pixels("the quick brown fox jumps over the lazy dog again", 80, 1000)
    lines = out.split("\n")
    assert len(lines) <= 3
    for ln in lines:
        assert _approx_w(ln, 80) <= 1000, ln


def test_wrap_caption_pixels_short_text_single_line():
    assert core.wrap_caption_pixels("hi", 34, 1000) == "hi"


def test_wrap_caption_pixels_empty():
    assert core.wrap_caption_pixels("", 34, 1000) == ""


def test_wrap_caption_pixels_never_exceeds_three_lines():
    text = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen"
    out = core.wrap_caption_pixels(text, 80, 800)
    assert len(out.split("\n")) <= 3


def test_caption_windows_wrapped_by_fontsize():
    """caption_windows_from_transcript must wrap text for the configured size."""
    lines = [{"start": 1.0, "end": 3.0,
              "text": "this caption is far too long to fit on one line at large sizes"}]
    windows = core.caption_windows_from_transcript(
        lines, chunk_offset=0.0, duration=10.0, fontsize=34)
    assert windows
    text = windows[0][2]
    assert "\n" in text  # wrapped


# --- save as defaults --------------------------------------------------------

def test_server_save_defaults_endpoint():
    from fastapi.testclient import TestClient
    import server as srv

    with TestClient(srv.app) as client:
        r = client.post("/api/save_defaults", json={
            "settings": {"overlay_fontsize_caption": 44,
                         "overlay_caption_box": False}})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        # applied to the live session settings AND persisted
        assert srv._settings["overlay_fontsize_caption"] == 44
        disk = core.load_settings()
        assert disk["overlay_fontsize_caption"] == 44
        # restore
        client.post("/api/save_defaults", json={
            "settings": {"overlay_fontsize_caption": 34,
                         "overlay_caption_box": True}})


def test_save_defaults_preserves_manual_segments():
    """Save-as-defaults must NOT wipe manual cuts (regression: the old
    DEFAULT-merge resurrected manual_segments=None, so the next generate
    silently reverted the trim to the auto-detected cuts)."""
    from fastapi.testclient import TestClient
    import server as srv

    with TestClient(srv.app) as client:
        manual = [[1.0, 4.0], [6.0, 9.0]]
        srv._settings["manual_segments"] = manual
        r = client.post("/api/save_defaults", json={
            "settings": {"overlay_fontsize_caption": 44}})
        assert r.status_code == 200
        assert srv._settings["manual_segments"] == manual
        disk = core.load_settings()
        assert disk["manual_segments"] == manual
        # restore
        client.post("/api/save_defaults", json={
            "settings": {"overlay_fontsize_caption": 34}})
