"""Caption timing: word-grouped windows, smoothing, multi-speaker toggle (Task 1)."""
import clipapp as core


SEG = {
    "start": 0.0, "end": 1.0,
    "words": [
        {"word": "hello", "start": 0.0, "end": 0.5},
        {"word": "big", "start": 0.5, "end": 0.9},
        {"word": "world", "start": 0.9, "end": 1.0},
    ],
}


def test_word_windows_two_to_four_words():
    out = core.build_word_windows([SEG], max_words=2)
    assert out, "no windows built"
    for s, e, text in out:
        assert len(text.split()) <= 2
    # contiguous: each window starts where the previous ended (within epsilon)
    for (s1, e1, _), (s2, e2, _) in zip(out, out[1:]):
        assert abs(e1 - s2) < 0.05
    assert abs(out[0][0] - 0.0) < 0.05
    assert abs(out[-1][1] - 1.0) < 0.05


def test_word_windows_respect_gaps():
    seg = {
        "start": 0.0, "end": 2.0,
        "words": [
            {"word": "before", "start": 0.0, "end": 0.5},
            {"word": "after", "start": 0.9, "end": 1.4},  # 0.4s gap
        ],
    }
    out = core.build_word_windows([seg], max_words=5, max_gap=0.3)
    # gap > max_gap forces two windows
    assert len(out) == 2


def test_sentence_punctuation_breaks():
    seg = {
        "start": 0.0, "end": 1.5,
        "words": [
            {"word": "stop.", "start": 0.0, "end": 0.4},
            {"word": "go", "start": 0.5, "end": 0.9},
        ],
    }
    out = core.build_word_windows([seg], max_words=5, max_gap=0.3)
    assert len(out) == 2
    assert out[0][2].endswith("stop.")


def test_smooth_windows_min_max():
    wins = [
        (0.0, 0.2, "tiny"),          # room until 1.0 -> extendable to 0.7
        (1.0, 5.0, "way too long text that keeps going and going"),
    ]
    out = core.smooth_windows(wins, min_dur=0.7, max_dur=4.0)
    # tiny window extended into the free room
    assert abs(out[0][1] - out[0][0] - 0.7) < 0.01
    # long window split
    assert any(
        (e - s) <= 4.0 for s, e, _ in out[1:]
    ), f"long window not split: {out}"


def test_smooth_windows_wedged_short_merges():
    wins = [
        (0.0, 0.2, "tiny"),
        (0.2, 5.0, "way too long text that keeps going and going"),
    ]
    out = core.smooth_windows(wins, min_dur=0.7, max_dur=4.0)
    # no free room -> tiny merges forward, total split respects the ceiling
    assert all((e - s) <= 4.0 + 1e-9 for s, e, _ in out)
    assert out[0][2].startswith("tiny")


def test_vod_lines_word_distribution():
    line = {"start": 0.0, "end": 2.0, "text": "a bbbb c"}
    out = core.build_word_windows_from_lines([line])
    assert out, "no windows from line"
    # single window covering the whole line
    s, e, text = out[0]
    assert abs(e - s - 2.0) < 0.01


def test_full_line_toggle_disables_word_mode():
    seg = {
        "start": 0.0, "end": 2.0,
        "words": [
            {"word": "keep", "start": 0.0, "end": 0.8},
            {"word": "whole", "start": 1.0, "end": 1.6},
        ],
    }
    out = core.windows_from_segments([seg], word_mode=False)
    assert len(out) == 1
    s, e, text = out[0]
    assert "keep" in text and "whole" in text


def test_transcribe_uses_word_timestamps():
    import inspect
    src = inspect.getsource(core.transcribe_to_windows)
    assert "word_timestamps=True" in src
