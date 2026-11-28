"""Regression tests for the final review findings."""
import os
import tempfile

import clipapp as core


def test_export_sig_changes_with_gameplay_only():
    a = core.export_sig("x.mp4", None, {"gameplay_only": False})
    b = core.export_sig("x.mp4", None, {"gameplay_only": True})
    assert a != b


def test_export_sig_changes_with_loudnorm():
    a = core.export_sig("x.mp4", None, {"loudnorm_enabled": True})
    b = core.export_sig("x.mp4", None, {"loudnorm_enabled": False})
    assert a != b


def _splice(segments, gameplay_only):
    """Mirror of render_captioned_vertical's splice, on a built filter."""
    fc = core._filter_9_16(
        segments, "420:480:0:600", "1536:864:192:108", 1.25,
        gameplay_only=gameplay_only)
    chain = "drawtext=textfile='x.txt':fontsize=40"
    return core._splice_overlay(fc, chain)


def test_sp_overlay_no_segments_stacked():
    fc = _splice(None, False)
    assert fc.count("[vbase]") >= 1
    assert "drawtext" in fc
    assert fc.rstrip().endswith("[v]")


def test_splice_no_segments_gameplay_only():
    fc = _splice(None, True)
    assert fc.count("[vbase]") >= 1
    assert "drawtext" in fc
    assert fc.rstrip().endswith("[v]")


def test_splice_segments_stacked():
    fc = _splice([(1.0, 2.0), (3.0, 4.0)], False)
    # video concat renames to [vbase], overlay runs, [v] re-emitted before
    # the audio branch continues
    assert "a=0[vbase];[vbase]drawtext" in fc
    assert ",setsar=1[v];" in fc
    assert fc.count("[vbase]") >= 1


def test_splice_segments_gameplay_only():
    fc = _splice([(1.0, 2.0)], True)
    assert "a=0[vbase];[vbase]drawtext" in fc
    assert ",setsar=1[v];" in fc
    assert fc.count("[vbase]") >= 1


def _make_test_src(tmp_path, name="src.mp4"):
    """Self-contained 6s A/V source (landscape, like real gameplay) for
    filter render tests. The gameplay crop (1536:864) assumes 1920x1080."""
    src = tmp_path / name
    core._run([
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=30:duration=6",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(src),
    ])
    return src


def test_segmented_loudnorm_filter_renders(tmp_path):
    """Regression: a chain label before loudnorm (",label,loudnorm") is an
    illegal filtergraph — the label ends the chain and loudnorm's input pad
    goes unbound. Only a real ffmpeg run catches this.
    """
    import subprocess
    fc = core._filter_9_16(
        [(1.0, 3.0)], "420:480:0:600", "1536:864:192:108", 1.25,
        gameplay_only=False, loudnorm=True)
    src = _make_test_src(tmp_path)
    out = tmp_path / "seg.mp4"
    res = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
         "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-crf", "18", "-preset", "ultrafast",
         "-c:a", "aac", "-t", "0.4", str(out)],
        capture_output=True, text=True)
    assert res.returncode == 0, (res.stderr or "")[-400:]
    assert out.exists()


def test_segmented_loudnorm_gameplay_only_renders(tmp_path):
    import subprocess
    fc = core._filter_9_16(
        [(1.0, 3.0)], "420:480:0:600", "1536:864:192:108", 1.25,
        gameplay_only=True, loudnorm=True)
    src = _make_test_src(tmp_path)
    out = tmp_path / "seggo.mp4"
    res = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
         "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-crf", "18", "-preset", "ultrafast",
         "-c:a", "aac", "-t", "0.4", str(out)],
        capture_output=True, text=True)
    assert res.returncode == 0, (res.stderr or "")[-400:]
    assert out.exists()


def test_remap_windows_empty():
    assert core.remap_windows_to_output([], [(1.0, 2.0)]) == []


def test_remap_windows_single_segment():
    # chunk 0-10s, kept 2-5s -> output time = chunk_t - 2
    windows = [(3.0, 4.0, "mid"), (0.5, 1.0, "dropped"), (4.5, 6.0, "clipped")]
    out = core.remap_windows_to_output(windows, [(2.0, 5.0)])
    # (3,4) fully inside -> (1,2)
    assert (1.0, 2.0, "mid") in out
    # (0.5,1.0) fully before -> dropped
    assert all(w[2] != "dropped" for w in out)
    # (4.5,6.0) straddles the end -> clipped to (2.5, 3.0)
    assert (2.5, 3.0, "clipped") in out


def test_remap_windows_multi_segment_shift():
    # kept 2-4 and 6-8: output 0-2 then 2-4
    windows = [(2.5, 3.5, "a"), (6.5, 7.5, "b")]
    out = core.remap_windows_to_output(windows, [(2.0, 4.0), (6.0, 8.0)])
    assert (0.5, 1.5, "a") in out
    # second segment: chunk 6.5 -> cumulative removed = 2.0 -> 6.5-6+2 = 2.5
    assert (2.5, 3.5, "b") in out


def test_remap_windows_no_segments_identity():
    windows = [(1.0, 2.0, "x")]
    assert core.remap_windows_to_output(windows, None) == windows
    assert core.remap_windows_to_output(windows, []) == windows


def test_chat_check_skips_gameplay_only(tmp_path, monkeypatch):
    import shutil
    import numpy as np
    from PIL import Image

    # Bright pixels at the very top of a 1080x1920 vertical: would warn in
    # stacked mode, must NOT warn in gameplay-only mode.
    p = tmp_path / "v.mp4"
    p.write_bytes(b"fake")
    bright = tmp_path / "bright.png"
    img = np.zeros((1920, 1080), dtype=np.uint8)
    img[:8, :] = 255
    Image.fromarray(img).save(bright)

    monkeypatch.setattr(core, "probe_video_dims", lambda q: (1080, 1920))
    monkeypatch.setattr(core, "probe_duration", lambda q: 10.0)
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS})

    n = {"i": 0}

    def fake_run(cmd, *a, **kw):
        n["i"] += 1
        # the function extracts to <tmp>/<i>.png — mirror that name
        shutil.copy(bright, tmp_path / f"{n['i'] - 1}.png")
        class R:
            returncode = 0
        return R()

    monkeypatch.setattr(core, "_run", fake_run)

    real_tempfile = core.tempfile

    class FakeDir:
        name = str(tmp_path)

        def __enter__(self):
            # tempfile.TemporaryDirectory's context manager yields the path
            return self.name

        def __exit__(self, *exc):
            return False

    class FakeTemp:
        def TemporaryDirectory(self, prefix=None):
            return FakeDir()

    monkeypatch.setattr(core, "tempfile", FakeTemp())

    # stacked: warns on the bright top edge
    core.DEFAULT_SETTINGS["gameplay_only"] = False
    try:
        assert core.check_vertical_chat_clip(
            str(p), "420:480:0:600", 1920, 1080) is not None
        # gameplay_only: silent
        core.DEFAULT_SETTINGS["gameplay_only"] = True
        assert core.check_vertical_chat_clip(
            str(p), "420:480:0:600", 1920, 1080) is None
    finally:
        core.DEFAULT_SETTINGS["gameplay_only"] = False


def test_chat_check_frame_h_zero_skips(tmp_path):
    p = tmp_path / "v.mp4"
    p.write_bytes(b"fake")
    assert core.check_vertical_chat_clip(
        str(p), "420:480:0:600", 1920, 0) is None


def test_escape_drawtext_survives_quoted_context():
    """The composed filter with an apostrophe must parse and render.

    ffmpeg's two-pass unescaping means a bare \\' inside single quotes
    terminates the quote early. The escape functions produce text that
    renders literally inside the quoted text='...' option.
    """
    font = core.escape_fontfile(core.resolve_font())
    chain = core.build_overlay_chain(
        font, "don't stop", [(0.2, 0.8, "it's 5:30")],
        {"overlay_fontsize_title": 56, "overlay_fontsize_caption": 34}, False)
    out_png = os.path.join(tempfile.gettempdir(), "apostrophe_smoke.png")
    res = core._run([
        "ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
        "-i", "color=c=black:s=1080x1920:d=1", "-vf", chain,
        "-frames:v", "1", out_png,
    ])
    assert res.returncode == 0, res.stderr[-400:]
    assert os.path.exists(out_png)
