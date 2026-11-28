"""Task 4: inaSpeechSegmenter engine behind vad_engine setting."""
import pytest

import clipapp as core


def test_engine_switch_default_silero():
    s = {**core.DEFAULT_SETTINGS}
    assert s.get("vad_engine", "silero") == "silero"


def test_unknown_engine_falls_back(monkeypatch, tmp_path):
    """An unknown vad_engine must use silero, not crash."""
    called = {}

    def fake_silero(path, settings, margin):
        called["engine"] = "silero"
        return [(0.0, 1.0)], "ok"

    monkeypatch.setattr(core, "_silero_segments", fake_silero)
    settings = {**core.DEFAULT_SETTINGS, "vad_engine": "banana"}
    src = tmp_path / "x.mp4"
    src.write_bytes(b"0" * 64)
    segs, msg = core.detect_segments(str(src), settings)
    assert called["engine"] == "silero"
    assert segs == [(0.0, 1.0)]


def test_ina_engine_called(monkeypatch, tmp_path):
    called = {}

    def fake_ina(path, settings):
        called["engine"] = "ina"
        return [(0.5, 2.5)]

    def fail_silero(*a, **k):
        raise AssertionError("silero should not run")

    monkeypatch.setattr(core, "_ina_segments", fake_ina)
    monkeypatch.setattr(core, "_silero_segments", fail_silero)
    settings = {**core.DEFAULT_SETTINGS, "vad_engine": "ina"}
    src = tmp_path / "x.mp4"
    src.write_bytes(b"0" * 64)
    segs, msg = core.detect_segments(str(src), settings)
    assert called["engine"] == "ina"
    assert segs == [(0.5, 2.5)]


def test_ina_segments_sorted_clamped(monkeypatch):
    """_ina_segments output is sorted, clamped to [0, dur], >= 0.05s.

    The installed inaSpeechSegmenter yields (label, start, end) TUPLES.
    """
    monkeypatch.setattr(core, "_ina_load_segmenter", lambda: FakeSegmenterCls())
    core._INA_MODEL = None  # reset cache
    try:
        segs = core._ina_segments("fake.mp4", {"vad_head_pad": 0.0, "vad_tail_pad": 0.0})
        assert segs == [(0.0, 0.4), (3.0, 4.0), (5.0, 6.2)]
    finally:
        core._INA_MODEL = None


class FakeSegmenterCls:
    """Matches the real API: ctor kwargs per 0.8.x, __call__ yields tuples."""

    def __init__(self, vad_engine="smn", detect_gender=False, **kw):
        pass

    def __call__(self, path):
        return [
            ("speech", 2.0, 1.0),      # reversed -> dropped
            ("speech", -0.5, 0.4),     # clamped
            ("male", 3.0, 4.0),        # male counts as speech (kept)
            ("speech", 5.0, 6.2),      # kept
            ("speech", 10.0, 10.02),   # too short -> dropped
            ("music", 11.0, 12.0),
        ]
