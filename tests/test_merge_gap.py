"""Auto-cut merge gap: keep-boxes within 1s of each other merge by default.

User request (2026-11-28): timeline boxes during auto cut should merge when
they are within 1 second of each other. The gap is the existing
`silence_merge_gap` setting — this raises its default 0.6 -> 1.0 and migrates
stored settings that still carry the old default.
"""
import json
import clipapp as core


def test_default_merge_gap_is_one_second():
    assert core.DEFAULT_SETTINGS["silence_merge_gap"] == 1.0


def test_engine_merges_one_second_gaps_with_default_settings():
    """Two speech runs 0.8s apart must merge under default settings
    (old default 0.6 would have kept them separate)."""
    settings = {**core.DEFAULT_SETTINGS, "silence_mode": "speech",
                "silence_head_pad": 0.0, "silence_tail_pad": 0.0}
    segs = core.merge_segments([(1.0, 2.0), (2.8, 4.0)],
                               float(settings["silence_merge_gap"]))
    assert segs == [(1.0, 4.0)]


def test_threshold_preview_merges_with_default_gap():
    """The threshold preview shares the engine's merging: two voice runs
    separated by 0.8s of silence merge at the 1.0 default."""
    frame_s = 512 / 16000
    n = int(8.0 / frame_s)
    probs = [0.0] * n
    # speech 1.0-2.0s and 2.8-4.0s at high probability
    for a, b in ((1.0, 2.0), (2.8, 4.0)):
        for i in range(int(a / frame_s), int(b / frame_s)):
            probs[i] = 0.9
    settings = {**core.DEFAULT_SETTINGS, "silence_head_pad": 0.0,
                "silence_tail_pad": 0.0}
    segs = core.threshold_probs_to_segments(probs, 0.5, settings)
    # frame quantization puts the start at 0.992 (frame 31 = 0.992s)
    assert len(segs) == 1 and abs(segs[0][1] - 4.0) < 0.05 and segs[0][0] < 1.05


def test_explicit_gap_still_wins():
    """A user who deliberately set a smaller gap keeps it."""
    settings = {**core.DEFAULT_SETTINGS, "silence_merge_gap": 0.3}
    segs = core.merge_segments([(1.0, 2.0), (2.8, 4.0)],
                               float(settings["silence_merge_gap"]))
    assert segs == [(1.0, 2.0), (2.8, 4.0)]


def test_stored_old_default_migrates_to_one_second():
    """settings.json written before the change carries 0.6 — that value was
    the old default, not a deliberate choice, so migrate it to 1.0."""
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        cfg = os.path.join(td, "settings.json")
        with open(cfg, "w", encoding="utf-8") as f:
            json.dump({"silence_merge_gap": 0.6, "chat_crop": "420:480:0:600"}, f)
        # load_settings reads SETTINGS_FILE; patch it
        orig = core.SETTINGS_FILE
        try:
            core.SETTINGS_FILE = type(orig)(cfg)
            loaded = core.load_settings()
            assert loaded["silence_merge_gap"] == 1.0
            # a deliberate non-default value survives
            with open(cfg, "w", encoding="utf-8") as f:
                json.dump({"silence_merge_gap": 0.4}, f)
            loaded = core.load_settings()
            assert loaded["silence_merge_gap"] == 0.4
        finally:
            core.SETTINGS_FILE = orig
