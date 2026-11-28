"""Task 2: real render progress from ffmpeg -progress parsing."""
import threading
import time
from typing import Callable

import clipapp as core


class FakeProc:
    """Popen-like fake that emits -progress lines then exits."""
    def __init__(self, total_us: int, steps: int = 4):
        self.total_us = total_us
        self.steps = steps
        self._lines = []
        for i in range(1, steps * 2 + 1):
            if i % 2 == 1:
                frac = (i // 2 + 1) / steps
                self._lines.append(f"out_time_us={int(total_us * frac)}\n")
            else:
                self._lines.append("progress=continue\n")
        self.stdout = iter(self._lines)
        self.stderr = iter([])
        self.returncode = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def wait(self):
        return 0


def test_parse_progress_lines():
    lines = iter([
        "out_time_us=1000000\n",
        "progress=continue\n",
        "out_time_us=2500000\n",
        "progress=continue\n",
        "",
    ])
    vals = core._parse_ffmpeg_progress(lines, total_us=5_000_000)
    assert vals == [0.2, 0.5]


def test_export_videos_reports_progress(tmp_path, monkeypatch):
    src = tmp_path / "in.mp4"
    src.write_bytes(b"x")
    outdir = tmp_path

    durations = {"in.mp4": 10.0, "outro.mp4": 2.0}

    def fake_probe(path, *a, **k):
        name = str(path).replace("\\", "/").split("/")[-1]
        return durations.get(name, 0.0)

    monkeypatch.setattr(core, "_probe_duration", fake_probe)
    monkeypatch.setattr(core, "_outro_duration", fake_probe)
    monkeypatch.setattr(core, "probe_video_dims", lambda p: (1920, 1080))
    monkeypatch.setattr(core, "_probe_has_audio", lambda p: True)

    def fake_popen(cmd, *a, **kw):
        # find which output this command writes
        cmd_s = " ".join(cmd)
        if "horizontal_16_9" in cmd_s:
            return FakeProc(total_us=10_000_000)
        return FakeProc(total_us=10_000_000)

    class FakeThreadPool:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def submit(self, fn, *args):
            import concurrent.futures
            f = concurrent.futures.Future()
            f.set_result(fn(*args))
            return f

    monkeypatch.setattr(core.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(core, "ThreadPoolExecutor", FakeThreadPool)

    calls: list[float] = []

    def cb(frac, desc=""):
        calls.append(frac)

    settings = {**core.DEFAULT_SETTINGS,
                "gameplay_crop": None, "chat_crop": "420:480:0:600",
                "gameplay_zoom": 1.25}
    h, v = core.export_videos(str(src), settings, None, quality="draft",
                              progress=cb)
    assert calls, "progress callback never fired"
    assert all(0.0 <= c <= 1.0 for c in calls)
    # progress should increase overall (coarse check)
    assert calls[-1] >= calls[0]
