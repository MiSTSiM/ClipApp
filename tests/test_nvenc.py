"""Task 9: NVENC GPU encoding toggle with auto-fallback."""
import pytest

import clipapp as core


def test_probe_nvenc_true(monkeypatch):
    monkeypatch.setattr(core, "_NVENC_AVAILABLE", None)  # clear cache
    monkeypatch.setattr(core.os.path, "getsize", lambda p: 1234)
    monkeypatch.setattr(core, "_run",
                        lambda *a, **k: type("R", (), {"returncode": 0, "stderr": ""})())
    assert core.gpu_encode_available() is True


def test_probe_nvenc_false_on_error(monkeypatch):
    monkeypatch.setattr(core, "_NVENC_AVAILABLE", None)
    def boom(*a, **k):
        return type("R", (), {"returncode": 1, "stderr": "no nvenc"})()
    monkeypatch.setattr(core, "_run", boom)
    assert core.gpu_encode_available() is False


def test_probe_nvenc_caches(monkeypatch):
    calls = []
    monkeypatch.setattr(core, "_NVENC_AVAILABLE", None)   # reset cache slot
    def fake_run(*a, **k):
        calls.append(1)
        return type("R", (), {"returncode": 0, "stderr": ""})()
    monkeypatch.setattr(core, "_run", fake_run)
    core.gpu_encode_available()
    core.gpu_encode_available()
    assert len(calls) == 1


def test_gpu_encode_args_shape():
    enc = core.quality_encode_args("standard", use_gpu=True)
    assert "h264_nvenc" in enc
    assert "-cq" in enc
    assert "-crf" not in enc
    enc_cpu = core.quality_encode_args("standard", use_gpu=False)
    assert "libx264" in enc_cpu


def test_export_videos_respects_use_gpu(monkeypatch, tmp_path):
    """use_gpu=True + nvenc present -> nvenc in command; missing -> fallback."""
    src = tmp_path / "in.mp4"
    src.write_bytes(b"x")
    captured = []

    def fake_enc(cmd, total_dur_s=0.0, on_frac=None):
        captured.append(" ".join(cmd))
        class R:
            returncode = 0
            stderr = ""
        return R()

    monkeypatch.setattr(core, "_encode_with_progress", fake_enc)
    monkeypatch.setattr(core, "probe_video_dims", lambda p: (1920, 1080))
    monkeypatch.setattr(core, "_probe_duration", lambda p: 10.0)
    monkeypatch.setattr(core, "_probe_has_audio", lambda p: True)
    monkeypatch.setattr(core, "gpu_encode_available", lambda: True)

    settings = {**core.DEFAULT_SETTINGS, "gameplay_crop": None,
                "chat_crop": "420:480:0:600", "gameplay_zoom": 1.25,
                "use_gpu": True, "quality": "standard"}
    core.export_videos(str(src), settings, [(0.0, 5.0)], quality="standard")
    assert any("h264_nvenc" in c for c in captured)


def test_export_videos_falls_back_without_gpu(monkeypatch, tmp_path):
    src = tmp_path / "in.mp4"
    src.write_bytes(b"x")
    captured = []

    def fake_enc(cmd, total_dur_s=0.0, on_frac=None):
        captured.append(" ".join(cmd))
        class R:
            returncode = 0
            stderr = ""
        return R()

    monkeypatch.setattr(core, "_encode_with_progress", fake_enc)
    monkeypatch.setattr(core, "probe_video_dims", lambda p: (1920, 1080))
    monkeypatch.setattr(core, "_probe_duration", lambda p: 10.0)
    monkeypatch.setattr(core, "_probe_has_audio", lambda p: True)
    monkeypatch.setattr(core, "gpu_encode_available", lambda: False)

    settings = {**core.DEFAULT_SETTINGS, "gameplay_crop": None,
                "chat_crop": "420:480:0:600", "gameplay_zoom": 1.25,
                "use_gpu": True}
    core.export_videos(str(src), settings, [(0.0, 5.0)], quality="standard")
    assert captured and all("libx264" in c for c in captured)
