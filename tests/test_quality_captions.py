"""Tests for the quality-preset and caption-styling features."""
import clipapp as core


def test_quality_encode_args_draft():
    args = core.quality_encode_args("draft")
    assert args == ["-c:v", "libx264", "-crf", "28", "-preset", "veryfast"]


def test_quality_encode_args_standard():
    args = core.quality_encode_args("standard")
    assert args == ["-c:v", "libx264", "-crf", "18", "-preset", "fast"]


def test_quality_encode_args_unknown_falls_back():
    args = core.quality_encode_args("bogus")
    assert args == core.quality_encode_args("standard")


def test_export_uses_quality_preset_draft():
    """export_videos must pass draft args when quality='draft'."""
    captured = {}

    def fake_run(cmd, total_dur_s=0.0, on_frac=None):
        captured.setdefault("cmds", []).append(cmd)
        class R:
            returncode = 0
            stderr = ""
            stdout = "{}"
        return R()

    import tempfile, os
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "in.mp4")
        open(src, "wb").write(b"fake")
        orig_run = core._encode_with_progress
        orig_probe = core.probe_video_dims
        core._encode_with_progress = fake_run
        core.probe_video_dims = lambda p: (1920, 1080)
        try:
            core.export_videos(
                src, {**core.DEFAULT_SETTINGS}, None, None, quality="draft")
        finally:
            core._encode_with_progress = orig_run
            core.probe_video_dims = orig_probe
        for cmd in captured["cmds"]:
            if "-crf" in cmd:
                i = cmd.index("-crf")
                assert cmd[i + 1] == "28", cmd
                assert "veryfast" in cmd, cmd
                return
    raise AssertionError("no encode command captured")


def test_export_uses_quality_preset_standard():
    captured = {}

    def fake_run(cmd, total_dur_s=0.0, on_frac=None):
        captured.setdefault("cmds", []).append(cmd)
        class R:
            returncode = 0
            stderr = ""
            stdout = "{}"
        return R()

    import tempfile, os
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "in.mp4")
        open(src, "wb").write(b"fake")
        orig_run = core._encode_with_progress
        orig_probe = core.probe_video_dims
        core._encode_with_progress = fake_run
        core.probe_video_dims = lambda p: (1920, 1080)
        try:
            core.export_videos(
                src, {**core.DEFAULT_SETTINGS}, None, None, quality="standard")
        finally:
            core._encode_with_progress = orig_run
            core.probe_video_dims = orig_probe
        for cmd in captured["cmds"]:
            if "-crf" in cmd:
                i = cmd.index("-crf")
                assert cmd[i + 1] == "18", cmd
                return
    raise AssertionError("no encode command captured")


def test_clean_caption_strips_arrows():
    assert core.clean_caption_text(">> hello there") == "hello there"
    assert core.clean_caption_text("> one") == "one"
    assert core.clean_caption_text(">>> triple") == "triple"
    assert core.clean_caption_text("  > spaced") == "spaced"
    assert core.clean_caption_text("no prefix") == "no prefix"
    assert core.clean_caption_text("") == ""
    # a > NOT at the start stays
    assert core.clean_caption_text("a > b") == "a > b"


def test_caption_windows_clean_text():
    windows = core.caption_windows_from_transcript(
        [{"start": 1.0, "end": 2.5, "text": ">> quoted speech"}],
        chunk_offset=0.0, duration=10.0)
    assert windows and windows[0][2] == "quoted speech"


def test_caption_box_toggle_in_chain():
    """Box off = no boxcolor in caption drawtext; title keeps its box."""
    s = {"overlay_fontsize_title": 56, "overlay_fontsize_caption": 34,
         "overlay_caption_box": False}
    font = core.escape_fontfile(core.resolve_font(""))
    chain = core.build_overlay_chain(font, "T", [(1.0, 2.0, "cap")], s, False)
    cap_part = chain.split("drawtext=")[2]
    assert "boxcolor" not in cap_part, cap_part
    title_part = chain.split("drawtext=")[1]
    assert "boxcolor" in title_part  # title keeps its box


def test_caption_box_default_on():
    s = {"overlay_fontsize_title": 56, "overlay_fontsize_caption": 34}
    font = core.escape_fontfile(core.resolve_font(""))
    chain = core.build_overlay_chain(font, "T", [(1.0, 2.0, "cap")], s, False)
    assert chain.count("boxcolor") == 2  # title + caption both boxed
