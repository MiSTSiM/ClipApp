"""drawtext escaping and overlay chain builders (title + captions)."""
import clipapp as core


def test_escape_drawtext():
    # Apostrophe becomes escaped-backslash + escaped-quote (two-pass safe);
    # the filter builders use textfile= for arbitrary text, this function
    # remains for inline values (fontfile paths).
    assert core.escape_drawtext("it's 5:30") == r"it\\'s 5\:30"
    assert core.escape_drawtext("100%") == r"100\%"
    assert core.escape_drawtext("plain") == "plain"


def test_escape_fontfile_windows():
    assert core.escape_fontfile(
        r"C:\Users\M\Fonts\Dortmund-ExtraBold.otf"
    ) == r"C\:/Users/M/Fonts/Dortmund-ExtraBold.otf"


def test_title_filter_shape():
    f = core.title_filter(r"C\:/f.ttf", 56, "Big Title")
    assert f.startswith("drawtext=textfile=")
    assert "fontfile='C\\:/f.ttf'" in f
    assert "if(lt(t,1.8),1,if(lt(t,2.2),(2.2-t)/0.4,0))" in f
    assert "(w-text_w)/2" in f
    assert "y=480-text_h-14" in f
    # title content is carried verbatim through a temp textfile
    import re
    m = re.search(r"textfile='([^']+)'", f)
    assert m, f
    with open(m.group(1).replace(r"\:", ":"), encoding="utf-8") as fh:
        assert fh.read() == "Big Title"


def test_captions_enable_windows():
    fs = core.captions_filters(r"C\:/f.ttf", 34, [(2.2, 4.0, "hello")])
    assert len(fs) == 1
    assert "between(t,2.200,4.000)" in fs[0]
    # 1-line 34px caption sits just below the seam (y = 480+14, centered)
    assert "y=494" in fs[0]


def test_captions_multiline_grows_downward():
    fs = core.captions_filters(
        r"C\:/f.ttf", 34, [(2.2, 4.0, "line one\nline two")])
    # block top anchored below the seam regardless of line count
    assert "y=494" in fs[0]


def test_build_overlay_chain_gameplay_only_keeps_seam():
    s = {"overlay_fontsize_title": 56, "overlay_fontsize_caption": 34}
    chain = core.build_overlay_chain(
        r"C\:/f.ttf", "Big Title", [(2.2, 4.0, "cap")], s, True)
    assert chain.count("drawtext=") == 2
    # title sits above the seam; caption below it (computed y for 1 line @34px)
    assert "y=480-text_h-14" in chain and "y=494" in chain

def test_build_overlay_chain_empty():
    s = {"overlay_fontsize_title": 56, "overlay_fontsize_caption": 34}
    assert core.build_overlay_chain(r"C\:/f.ttf", "", [], s, False) == ""


def test_resolve_font_prefers_dortmund():
    # Dortmund-ExtraBold is installed on this machine
    p = core.resolve_font("")
    assert "Dortmund" in p
