"""Task 8: silence-cut quality — calibration, padding, merge gap."""
import numpy as np
import pytest

import clipapp as core


def test_calibrate_threshold_bimodal():
    """Clear speech/silence split -> threshold between the two modes."""
    # silence ~0.05, speech ~0.9
    probs = [0.05] * 50 + [0.9] * 50
    t = core.calibrate_vad_threshold(probs)
    assert 0.1 < t < 0.85


def test_calibrate_threshold_uses_settings_floor_ceiling():
    probs = [0.2] * 50 + [0.3] * 50   # barely separated
    t = core.calibrate_vad_threshold(probs, lo=0.25, hi=0.75)
    assert 0.25 <= t <= 0.75


def test_calibrate_threshold_flat_input_returns_default():
    probs = [0.5] * 100
    assert core.calibrate_vad_threshold(probs, default=0.5) == 0.5


def test_asymmetric_padding_applied():
    ts = [{"start": 32000, "end": 64000}]   # 2.0s..4.0s at 16k
    segs = core.pad_segments(ts, head_pad=0.16, tail_pad=0.4)
    assert abs(segs[0][0] - (2.0 - 0.16)) < 1e-6
    assert abs(segs[0][1] - (4.0 + 0.4)) < 1e-6


def test_merge_gap_configurable():
    segs_in = [(0.0, 1.0), (1.5, 2.0), (4.0, 5.0)]
    # merge gap 0.6 -> first two merge, third stays
    segs = core.merge_segments(segs_in, gap=0.6)
    assert len(segs) == 2
    assert segs[0] == (0.0, 2.0)
    assert segs[1] == (4.0, 5.0)
    # merge gap 0.1 -> all three stay separate
    segs2 = core.merge_segments(segs_in, gap=0.1)
    assert len(segs2) == 3
