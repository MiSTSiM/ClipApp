"""Task 1: waveform peaks for timeline shading."""
import numpy as np
import pytest

import clipapp as core


def _make_wav(path, second_layout):
    """Build a small wav: loud-quiet-loud pattern."""
    import wave
    sr = 16000
    frames = []
    for sec, amp in enumerate(second_layout):
        t = np.arange(sr) / sr
        tone = (np.sin(2 * np.pi * 440 * t) * amp * 32767 * 0.9).astype(np.int16)
        frames.append(tone)
    data = np.concatenate(frames)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(data.tobytes())
    return sr * len(second_layout)


def test_audio_peaks_shape_and_norm(tmp_path):
    dur_samples = _make_wav(tmp_path / "a.wav", [1.0, 0.05, 1.0])
    peaks = core.audio_peaks(str(tmp_path / "a.wav"), buckets=30)
    assert len(peaks) == 30
    assert max(peaks) <= 1.0 + 1e-9
    assert max(peaks) > 0.5          # loud sections present
    # middle third (quiet) should be clearly quieter than outer thirds
    mid = peaks[10:20]
    outer = peaks[:8] + peaks[22:]
    assert np.mean(mid) < np.mean(outer) * 0.5


def test_audio_peaks_cache(tmp_path):
    _make_wav(tmp_path / "a.wav", [1.0, 0.05, 1.0])
    p = str(tmp_path / "a.wav")
    a = core.audio_peaks(p, buckets=30)
    b = core.audio_peaks(p, buckets=30)
    assert a == b                    # second call served from cache (same list)
