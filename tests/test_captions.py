"""Caption window building: wrapping, transcript mapping, whisper hook."""
import clipapp as core
import pytest


@pytest.fixture(autouse=True)
def _full_line_mode(monkeypatch):
    """These tests pin clamping/wrapping behavior, not word-timing splits."""
    monkeypatch.setattr(core, "load_settings", lambda: {"caption_word_mode": False})


def test_wrap_caption_short_unchanged():
    assert core.wrap_caption("one two three") == "one two three"


def test_wrap_caption_two_lines_max():
    long = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu"
    w = core.wrap_caption(long)
    lines = w.split("\n")
    assert len(lines) == 2
    assert all(len(l) <= 28 for l in lines)


def test_wrap_caption_three_line_text_truncates():
    very_long = "word " * 30
    w = core.wrap_caption(very_long.strip())
    assert w.count("\n") == 1
    assert w.endswith("...")


def test_caption_windows_offset_and_clamp():
    lines = [
        {"start": 40.0, "end": 42.0, "text": "in moment"},
        {"start": 0.0, "end": 3.0, "text": "before chunk"},
        {"start": 200.0, "end": 202.0, "text": "after"},
    ]
    w = core.caption_windows_from_transcript(lines, chunk_offset=45.0, duration=30.0)
    # 40-45=-5..-3 is fully before the chunk start -> dropped.
    assert [x[2] for x in w] == []
    # Straddling lines are clamped into the chunk.
    w2 = core.caption_windows_from_transcript(
        [{"start": 40.0, "end": 48.0, "text": "straddle"}], 45.0, 30.0)
    assert len(w2) == 1
    assert w2[0][0] == 0.0 and abs(w2[0][1] - 3.0) < 0.01
    assert all(0.0 <= s < e <= 30.0 for s, e, _ in w)


def test_caption_windows_mid_chunk():
    lines = [{"start": 50.0, "end": 52.5, "text": "hello there"}]
    w = core.caption_windows_from_transcript(lines, chunk_offset=45.0, duration=30.0)
    assert len(w) == 1
    assert abs(w[0][0] - 5.0) < 0.01
    assert abs(w[0][1] - 7.5) < 0.01
    assert w[0][2] == "hello there"


def test_caption_windows_empty():
    assert core.caption_windows_from_transcript([], 45.0, 30.0) == []
