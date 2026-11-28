"""Task 2: title plate toggle, outline thickness, hex font colors."""
import clipapp as core
import pytest


@pytest.fixture(autouse=True)
def _off(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "load_settings", lambda: {})


S = {
    "overlay_fontsize_title": 56,
    "overlay_fontsize_caption": 34,
    "overlay_title_box": False,
    "overlay_outline_title": 5,
    "overlay_outline_caption": 6,
    "overlay_color_title": "#ff8800",
    "overlay_color_caption": "#00ff88",
}


def _title():
    font = core.escape_fontfile(core.resolve_font(""))
    return core.title_filter(font, S["overlay_fontsize_title"], "T",
                             box=S["overlay_title_box"],
                             outline=S["overlay_outline_title"],
                             color=S["overlay_color_title"])


def _caps():
    font = core.escape_fontfile(core.resolve_font(""))
    return core.captions_filters(font, S["overlay_fontsize_caption"],
                                 [(1.0, 2.0, "hi")],
                                 box=True,
                                 outline=S["overlay_outline_caption"],
                                 color=S["overlay_color_caption"])


def test_title_filter_no_box():
    tf = _title()
    assert "box=1" not in tf


def test_outline_thickness_passes_through():
    assert "borderw=5" in _title()
    assert "borderw=6" in _caps()[0]


def test_outline_zero_omits_border():
    font = core.escape_fontfile(core.resolve_font(""))
    tf = core.title_filter(font, 56, "T", box=True, outline=0)
    assert "borderw=0" in tf
    cf = core.captions_filters(font, 34, [(1.0, 2.0, "hi")], outline=0)
    assert "borderw=0" in cf[0]


def test_fontcolor_hex_applied():
    assert "fontcolor=#ff8800" in _title()
    assert "fontcolor=#00ff88" in _caps()[0]


def test_fontcolor_invalid_falls_back():
    font = core.escape_fontfile(core.resolve_font(""))
    tf = core.title_filter(font, 56, "T", box=True, outline=2,
                           color="javascript:alert(1)")
    assert "fontcolor=javascript" not in tf
    assert "fontcolor=white" in tf
    cf = core.captions_filters(font, 34, [(1.0, 2.0, "hi")], color="#12")
    assert "fontcolor=white" in cf[0]


def test_hex_color_helper():
    assert core._hex_color({"k": "#ff8800"}, "k") == "#ff8800"
    assert core._hex_color({"k": "#12"}, "k") == "white"
    assert core._hex_color({"k": "javascript:alert(1)"}, "k") == "white"
    assert core._hex_color({}, "k") == "white"


def test_real_render_styling(tmp_path):
    """Real ffmpeg: plate off, thick outline, orange title."""
    font = core.escape_fontfile(core.resolve_font(""))
    chain = core.build_overlay_chain(
        font, "STYLED", [(0.0, 3.0, "caption here")],
        {"overlay_fontsize_title": 56, "overlay_fontsize_caption": 34,
         "overlay_title_box": False, "overlay_outline_title": 8,
         "overlay_color_title": "#ff8800",
         "overlay_outline_caption": 6,
         "overlay_color_caption": "#00ff88"},
        False)
    cmd = ["ffmpeg", "-y", "-f", "lavfi",
           "-i", "color=c=black:s=1080x1920:d=4,format=yuv420p",
           "-vf", chain + ",setsar=1", "-ss", "1.0", "-frames:v", "1",
           str(tmp_path / "styled.png")]
    r = core._run(cmd)
    assert r.returncode == 0, r.stderr[-400:]
