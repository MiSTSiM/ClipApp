"""export_videos must run the 16:9 and 9:16 encodes concurrently."""
import threading
import time

import clipapp as core


def test_export_runs_two_commands_via_threads(monkeypatch):
    """Both encode commands are built and run in parallel threads."""
    calls = []
    active = threading.Semaphore(0)

    def fake_run(cmd, *a, **kw):
        calls.append((cmd, threading.current_thread().name))
        active.release()
        if cmd[0] == "ffmpeg" and cmd[-1].endswith(".mp4"):
            time.sleep(0.2)
        class R:
            returncode = 0
            stderr = ""
            stdout = "{}"
        return R()

    monkeypatch.setattr(core, "_encode_with_progress", fake_run)
    monkeypatch.setattr(core, "probe_video_dims", lambda p: (1920, 1080))

    h, v = core.export_videos(
        "fake.mp4",
        {"gameplay_only": False, "chat_crop": "420:480:0:600"},
    )
    # two encode commands + any ffprobe calls (duration/audio probes)
    encodes = [c for c in calls
               if c[0][-1].endswith(("horizontal_16_9.mp4", "vertical_9_16.mp4"))]
    assert len(encodes) == 2
    outs = [c[0][-1] for c in encodes]
    assert any("horizontal_16_9" in o for o in outs)
    assert any("vertical_9_16" in o for o in outs)


def test_export_encodes_overlap_in_time(monkeypatch):
    """The two encodes actually run concurrently, not sequentially."""
    starts, ends = [], []

    def fake_run(cmd, *a, **kw):
        starts.append(time.monotonic())
        if cmd[0] == "ffmpeg" and cmd[-1].endswith(".mp4"):
            time.sleep(0.2)
        ends.append(time.monotonic())
        class R:
            returncode = 0
            stderr = ""
            stdout = "{}"
        return R()

    monkeypatch.setattr(core, "_encode_with_progress", fake_run)
    monkeypatch.setattr(core, "probe_video_dims", lambda p: (1920, 1080))
    core.export_videos("fake.mp4", {"gameplay_only": False, "chat_crop": "420:480:0:600"})
    total = max(ends) - min(starts)
    assert total < 0.35, f"encodes look sequential: {total:.2f}s for two 0.2s encodes"


def test_export_raises_on_encode_failure(monkeypatch):
    """A failing 9:16 encode still raises the same RuntimeError message."""

    def fake_run(cmd, *a, **kw):
        class R:
            returncode = 0 if "horizontal_16_9" in cmd[-1] else 1
            stderr = "boom"
            stdout = "{}"
        return R()

    monkeypatch.setattr(core, "_encode_with_progress", fake_run)
    monkeypatch.setattr(core, "probe_video_dims", lambda p: (1920, 1080))

    import pytest
    with pytest.raises(RuntimeError, match="FFmpeg 9:16 failed"):
        core.export_videos("fake.mp4", {"gameplay_only": False, "chat_crop": "420:480:0:600"})
