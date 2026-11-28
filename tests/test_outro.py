"""Task 4: outro stitching (9:16 tail) + optional captioned 16:9 (intro lead)."""
import os

import clipapp as core
import pytest


OUTRO = "outro_default/Clips Intro.mp4"


def test_outro_duration_queried():
    d = core._outro_duration(OUTRO)
    assert 2.0 < d < 3.2  # real asset is ~2.58s


def test_probe_has_audio_true():
    assert core._probe_has_audio(OUTRO) is True


def test_filter_916_appends_outro_branch():
    fc = core._filter_9_16(
        [(1.0, 2.0)], "420:480:0:600", None, 1.25,
        gameplay_only=False, loudnorm=True,
        outro=OUTRO, xfade=0.5, content_dur=6.0)
    assert "xfade=transition=fade:duration=0.5" in fc
    assert "crop=1080:1920" in fc          # pre-designed center-crop
    assert "[v]" in fc                     # terminal video label present
    assert fc.rstrip().endswith("[a]")     # audio chain still terminal


def test_filter_916_outro_center_crops():
    fc = core._filter_9_16(
        [(1.0, 2.0)], "420:480:0:600", None, 1.25,
        gameplay_only=False, loudnorm=True,
        outro=OUTRO, xfade=0.5, content_dur=6.0)
    # outro stream: scale to fill then center-crop
    assert "force_original_aspect_ratio=increase" in fc
    assert "acrossfade" in fc or "concat=n=2:v=0:a=1" in fc


def test_filter_169_prepends_outro():
    fc = core._filter_16_9(
        [(1.0, 2.0)], loudnorm=True,
        intro=OUTRO, xfade=0.5)
    assert "xfade=transition=fade:duration=0.5" in fc
    assert "[vout]" in fc


def test_export_videos_wires_outro_flags(tmp_path, monkeypatch):
    """export_videos builds xfade command when outro_enabled; 16:9 captioned
    command when extra_16x9."""
    # tiny real video to encode quickly
    src = tmp_path / "src.mp4"
    core._run(["ffmpeg", "-y", "-f", "lavfi",
               "-i", "testsrc=size=320x568:rate=15:duration=1",
               "-c:v", "libx264", "-preset", "ultrafast", "-crf", "35",
               "-pix_fmt", "yuv420p", str(src)])
    settings = dict(core.DEFAULT_SETTINGS)
    settings.update({
        "chat_crop": "420:480:0:600", "gameplay_zoom": 1.25,
        "gameplay_crop": None, "outro_enabled": True,
        "outro_path": OUTRO, "outro_xfade": 0.5, "extra_16x9": False,
    })
    h, v = core.export_videos(str(src), settings, None,
                              quality="draft", progress=lambda *a, **k: None)
    # both outputs exist and the vertical is longer than the source (outro)
    assert os.path.exists(h) and os.path.exists(v)
    vd = core._probe_duration(v)
    assert vd > 1.0 + 2.0 - 0.6  # 1s src + ~2.58s outro - 0.5 xfade (slack)


def test_export_sig_includes_outro():
    s1 = core.export_sig("x.mp4", None, {"chat_crop": "a", "gameplay_zoom": 1,
                          "gameplay_crop": None, "outro_enabled": False,
                          "outro_xfade": 0.5, "extra_16x9": False})
    s2 = core.export_sig("x.mp4", None, {"chat_crop": "a", "gameplay_zoom": 1,
                          "gameplay_crop": None, "outro_enabled": True,
                          "outro_xfade": 0.5, "extra_16x9": False})
    s3 = core.export_sig("x.mp4", None, {"chat_crop": "a", "gameplay_zoom": 1,
                          "gameplay_crop": None, "outro_enabled": True,
                          "outro_xfade": 0.5, "extra_16x9": True})
    assert s1 != s2 != s3

def test_tail_stitch_audio_fades_content_into_outro(tmp_path):
    """9:16 tail stitch: the CONTENT audio must play first and crossfade
    INTO the outro audio (matching the video order). Regression: the
    acrossfade inputs were swapped, so the outro audio led the clip."""
    src = tmp_path / "src.mp4"
    core._run(["ffmpeg", "-y", "-f", "lavfi",
               "-i", "testsrc=size=320x568:rate=30:duration=1",
               "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
               "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(src)])
    fc = core._filter_9_16(
        None, "420:480:0:600", None, 1.0, False, False,
        outro="outro_default/Clips Intro.mp4", xfade=0.5,
        content_dur=1.0, input_path=str(src))
    assert "[amain][oa]acrossfade" in fc
    assert "[oa][amain]acrossfade" not in fc
    # video still content-first
    assert "[vmain2][oo]xfade" in fc
