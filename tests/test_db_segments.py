"""dB-mode (silencedetect) regression tests."""
import pytest

import clipapp as core


def test_db_segments_balanced_silences(monkeypatch):
    """Every silence_start has a matching silence_end (the normal case).

    Regression: 'duration' was only assigned in the unbalanced branch, so a
    fully-paired silencedetect log crashed with UnboundLocalError.
    """
    log = (
        "[silencedetect @ 0x0] silence_start: 1.0\n"
        "[silencedetect @ 0x0] silence_end: 1.8 | silence_duration: 0.8\n"
        "[silencedetect @ 0x0] silence_start: 3.0\n"
        "[silencedetect @ 0x0] silence_end: 3.6 | silence_duration: 0.6\n"
    )

    class R:
        returncode = 0
        stdout = ""
        stderr = log

    monkeypatch.setattr(core, "_run", lambda cmd: R())
    monkeypatch.setattr(core, "probe_duration", lambda p: 5.0)
    segs, msg = core._ffmpeg_db_segments("fake.mp4", {"threshold": "-30dB"}, "0.2,0.25")
    # Speech = everything except 1.0-1.8 and 3.0-3.6, with pads applied.
    # seg1: end 1.0+0.25=1.25 (tail pad), seg2: start 1.8-0.2=1.6 -> merge? gap 0.35<0.6 merges
    assert isinstance(segs, list) and segs, "no segments returned"
    assert segs[0][0] == pytest.approx(0.0)
    assert "dB trim" in msg


def test_db_segments_unbalanced_tail_silence(monkeypatch):
    """Clip ending mid-silence: trailing start with no end pads to EOD."""
    log = (
        "[silencedetect @ 0x0] silence_start: 4.2\n"
        "[silencedetect @ 0x0] silence_end: 4.6 | silence_duration: 0.4\n"
        "[silencedetect @ 0x0] silence_start: 4.9\n"
    )

    class R:
        returncode = 0
        stdout = ""
        stderr = log

    monkeypatch.setattr(core, "_run", lambda cmd: R())
    monkeypatch.setattr(core, "probe_duration", lambda p: 5.5)
    segs, msg = core._ffmpeg_db_segments("fake.mp4", {"threshold": "-30dB"}, "0.1,0.1")
    assert isinstance(segs, list)
    # Trailing silence runs to EOD — no phantom keep after it, and no keep
    # segment may extend past the last silence's start + tail pad.
    assert all(e <= 5.0 + 1e-6 for _, e in segs)


def test_segments_from_silences_trailing_to_eod():
    """Silence running to end-of-file must not fabricate a trailing keep."""
    # speech 0-2, silence 2-5 (EOD at 5)
    segs = core._segments_from_silences([(2.0, 5.0)], 5.0, 0.1, 0.1)
    assert segs == [(0.0, 2.1)]  # pre-pad into the silence, nothing after


def test_segments_from_silences_interior():
    """Interior silence keeps speech on both sides with pads."""
    segs = core._segments_from_silences([(2.0, 3.0)], 5.0, 0.1, 0.1)
    assert segs == [(0.0, 2.1), (2.9, 5.0)]


def test_db_segments_no_silence(monkeypatch):
    class R:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(core, "_run", lambda cmd: R())
    monkeypatch.setattr(core, "probe_duration", lambda p: 5.0)
    segs, msg = core._ffmpeg_db_segments("fake.mp4", {"threshold": "-30dB"}, "0.2,0.25")
    assert segs is None
    assert "No silence" in msg
