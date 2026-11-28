"""gameplay_only mode: vertical output is gameplay filling 1080x1920."""
import clipapp as core


def test_gameplay_only_no_chat_no_vstack():
    f = core._filter_9_16(
        [(1.0, 2.0)], "420:480:0:600", "1536:864:192:108", 1.25, True)
    assert "vstack" not in f
    assert "420:480" not in f
    assert "scale=1080:1920" in f
    assert "[v]" in f


def test_gameplay_only_no_segments():
    f = core._filter_9_16(None, "420:480:0:600", "1536:864:192:108", 1.25, True)
    assert "vstack" not in f
    assert "scale=1080:1920" in f
    assert f.count("crop=1080:1920") == 1


def test_stacked_mode_unchanged():
    f = core._filter_9_16(
        [(1.0, 2.0)], "420:480:0:600", "1536:864:192:108", 1.25, False)
    assert "vstack=inputs=2" in f


def test_stacked_mode_loudnorm_in_audio():
    f = core._filter_9_16(
        [(1.0, 2.0)], "420:480:0:600", "1536:864:192:108", 1.25, False,
        loudnorm=True)
    assert "loudnorm=I=-14:TP=-1.5:LRA=11" in f


def test_gameplay_only_loudnorm_in_audio():
    f = core._filter_9_16(
        [(1.0, 2.0)], "420:480:0:600", "1536:864:192:108", 1.25, True,
        loudnorm=True)
    assert "loudnorm=I=-14:TP=-1.5:LRA=11" in f
