"""Local Twitch clip screening & re-framing pipeline.

Pipeline: yt-dlp download -> optional speech-based trim (Silero VAD via ONNX
Runtime, CPU) or dB-based trim (ffmpeg silencedetect) -> export 16:9 horizontal
+ 9:16 vertical (1080x1920: chat panel on top, gameplay centered on bottom).
Plain-English settings via a local Ollama text model. Layout (chat/side panel +
gameplay region) is detected with deterministic frame analysis.

Target: Windows + RTX 3060 Ti (8GB). VAD runs on CPU via ONNX Runtime so VRAM
stays free for Ollama / FFmpeg, and the install footprint stays small (no torch).

Design notes
------------
* One encode per output, never two. Speech/silence segments are folded into the
  export filter_complex instead of being written to an intermediate file.
  The 16:9 output is stream-copied (-c copy) when no trimming is needed.
* VAD uses the official Silero ONNX model directly via onnxruntime — no torch
  dependency. The ~4MB model file is downloaded on first use and cached.
* dB mode uses ffmpeg's built-in silencedetect filter — no external auto-editor
  dependency. Both modes feed the same single-encode segments pipeline.
* Errors are raised to the UI rather than printed and swallowed.
* Settings persist to settings.json across restarts.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import wave
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from functools import lru_cache

import numpy as np
from openai import OpenAI
from PIL import Image, ImageDraw


# ---------------------------------------------------------------------------
# Paths & config
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent if "__file__" in globals() else Path(os.getcwd())
DOWNLOADS = ROOT / "downloads"
EXPORTS = ROOT / "exports"
MODELS = ROOT / "models"
SETTINGS_FILE = ROOT / "settings.json"
DOWNLOADS.mkdir(exist_ok=True)
EXPORTS.mkdir(exist_ok=True)
MODELS.mkdir(exist_ok=True)

OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
TEXT_MODEL = os.environ.get("CLIP_TEXT_MODEL", "qwen2.5:3b-instruct")

# Silero VAD ONNX model — official weights from the silero-vad repo (MIT license).
# Downloaded once on first use and cached in models/silero_vad.onnx (~4 MB).
SILERO_VAD_URL = "https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx"
SILERO_VAD_PATH = MODELS / "silero_vad.onnx"

DEFAULT_SETTINGS: dict[str, Any] = {
    "silence_mode": "speech",        # "speech" (Silero VAD) | "db" (ffmpeg silencedetect)
    "threshold": "-15dB",            # dB floor, used only in db mode
    "silence_margin": "0.6s",        # lead-in/out: "0.6s" or "0.2s,0.6s"
    "vad_threshold": 0.5,            # Silero speech-probability threshold (0.1-0.9)
    "vad_min_silence_ms": 100,       # min silence (ms) to split speech segments
    "vod_pad": 45,                   # +-context (s) around a selected VOD moment
    "use_gpu": False,                # NVENC (h264_nvenc) when available
    "vad_engine": "silero",          # "silero" | "ina" (inaSpeechSegmenter)
    "silence_sensitivity": 50,       # 0-100 slider; lower keeps more speech
    "silence_head_pad": 0.16,        # seconds kept before speech onset
    "silence_tail_pad": 0.2,         # seconds kept after speech ends
    "silence_merge_gap": 1.0,        # merge windows separated by < this many seconds
    "db_min_silence_s": 0.6,         # min silence (seconds) to cut in db mode
    "chat_crop": "420:480:0:600",    # w:h:x:y on the source frame
    "gameplay_zoom": 1.25,           # center zoom factor (>= 1.0, no squishing)
    "gameplay_x0": 0.0,              # left edge of gameplay area, 0..1 of width (0 = full frame)
    "gameplay_crop": "",             # explicit "w:h:x:y"; "" = auto (centered from zoom + x0)
    "overlay_color_title": "#ffffff",   # caption/title base font colors (hex)
    "overlay_color_caption": "#ffffff",
    "overlay_title_box": True,       # title background plate
    "overlay_outline_title": 2,
    "overlay_outline_caption": 2,
    "caption_word_mode": True,       # word-grouped caption windows
    "upload_description_default": (
        "Live soon\nHere:  @MiST_aol  \nAnd Here: "
        "https://www.twitch.tv/mist_aol"),
    "outro_enabled": False,          # stitch outro asset onto the 9:16 tail
    "outro_xfade": 0.5,              # crossfade seconds for outro/intro stitch
    "outro_path": "outro_default/Clips Intro.mp4",
    "extra_16x9": False,             # also render a captioned 16:9 (intro-led)
    "gameplay_only": False,          # vertical output = gameplay filling 1080x1920, no chat panel
    "loudnorm_enabled": False,       # normalize loudness to -14 LUFS on both outputs
    "quality": "standard",           # render preset: 'draft' (fast review) or 'standard'
    "overlay_title": "",             # title burned in by Post FX
    "overlay_font": "",              # font path; "" = Dortmund-ExtraBold, then Impact
    "overlay_fontsize_title": 56,    # title drawtext size (px)
    "overlay_fontsize_caption": 34,  # caption drawtext size (px)
    "captions_enabled": False,       # Post FX: include rolling captions
    "chat_check_enabled": True,      # warn when chat looks clipped in the vertical
    "overlay_caption_box": True,     # black plate behind captions (off = outline only)
    "video_start": 0.0,              # trim: keep from this second (0 = beginning)
    "video_end": 0.0,                # trim: keep up to this second (0 = end of clip)
    "manual_segments": None,         # None = auto silence trim; else list of [start,end] kept regions
}

client = OpenAI(base_url=OLLAMA_BASE_URL, api_key="ollama")

_VAD_MODEL = None  # lazily loaded SileroVAD instance (CPU, ONNX Runtime)


# ---------------------------------------------------------------------------
# Settings persistence
# ---------------------------------------------------------------------------
def load_settings() -> dict[str, Any]:
    if SETTINGS_FILE.exists():
        try:
            saved = json.loads(SETTINGS_FILE.read_text())
            if isinstance(saved, dict):
                merged = {**DEFAULT_SETTINGS, **saved}
                return migrate_threshold_settings(merged)
        except Exception:
            pass
    return DEFAULT_SETTINGS.copy()


def save_settings(s: dict[str, Any]) -> None:
    try:
        SETTINGS_FILE.write_text(json.dumps(s, indent=2))
    except Exception as e:
        print(f"Could not save settings: {e}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
# Render quality presets: (crf, x264 preset, vertical output height, name).
# draft = fast low-res review encode; standard = the classic full-quality one.
QUALITY_PRESETS = {
    "draft": {"crf": 28, "preset": "veryfast", "vert_h": 1280, "horiz_w": 1280},
    "standard": {"crf": 18, "preset": "fast", "vert_h": 1920, "horiz_w": 1920},
}


def quality_encode_args(quality: str, use_gpu: bool | None = None) -> list[str]:
    """Encoder args for a quality preset name (unknown names fall back to
    standard). CPU: ["-c:v","libx264","-crf",N,"-preset",P]. GPU: NVENC with
    -cq (NVENC's constant-quality) at a slightly higher value for parity."""
    p = QUALITY_PRESETS.get(quality, QUALITY_PRESETS["standard"])
    if use_gpu is None:
        use_gpu = False
    if use_gpu:
        # NVENC quality scales differently than x264 CRF; +4 keeps a similar
        # perceptual level while still being far faster than the CPU encode.
        cq = min(51, int(p["crf"]) + 4)
        return ["-c:v", "h264_nvenc", "-cq", str(cq), "-preset", "p4",
                "-rc", "vbr"]
    return ["-c:v", "libx264", "-crf", str(p["crf"]), "-preset", p["preset"]]


_NVENC_AVAILABLE: bool | None = None


def gpu_encode_available() -> bool:
    """True when this ffmpeg can encode h264_nvenc. Probed once, cached."""
    global _NVENC_AVAILABLE
    if _NVENC_AVAILABLE is None:
        try:
            fd, probe_out = tempfile.mkstemp(suffix=".mp4")
            os.close(fd)
            try:
                res = _run([
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi",
                    "-i", "testsrc=size=320x180:rate=30:duration=0.5",
                    "-c:v", "h264_nvenc", "-pix_fmt", "yuv420p", probe_out,
                ], timeout=60.0)
                _NVENC_AVAILABLE = (
                    res.returncode == 0
                    and os.path.exists(probe_out)
                    and os.path.getsize(probe_out) > 0
                )
            finally:
                try:
                    os.remove(probe_out)
                except OSError:
                    pass
        except Exception:
            _NVENC_AVAILABLE = False
    return _NVENC_AVAILABLE


def clean_caption_text(text: str) -> str:
    """Strip chat-quote artifacts from caption text.

    Transcript lines often start with '>' / '>>' prefixes (chat quoting). All
    leading '>' characters (and whitespace around them) are removed; other
    text passes through untouched.
    """
    if not text:
        return text
    return text.lstrip().lstrip(">").lstrip()
# handle whenever an ffmpeg process starts, so in-flight encodes can be
# terminated on window close. Also called with None when it exits.
_on_ffmpeg_proc = None


# Hook set by server.py for the native launcher: called with the Popen
# handle whenever an ffmpeg process starts, so in-flight encodes can be
# terminated on window close. Also called with None when it exits.
_on_ffmpeg_proc = None


def _run(cmd: list[str], timeout: float = 1800.0) -> subprocess.CompletedProcess:
    """Run a subprocess with capture and a timeout (default 30 min).

    yt-dlp downloads and ffmpeg encodes of long clips can take a while, but a
    hung process should not block the UI forever. Raises TimeoutExpired on
    the caller, which surfaces to the status box.

    ffmpeg invocations are reported to _on_ffmpeg_proc (set by server.py for
    the native launcher) with the Popen handle on start and None on exit, so
    in-flight encodes can be terminated on app close.
    """
    is_ffmpeg = bool(cmd) and os.path.basename(cmd[0]).startswith("ffmpeg")
    if is_ffmpeg and _on_ffmpeg_proc is not None:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        try:
            _on_ffmpeg_proc(proc)
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            raise
        finally:
            try:
                _on_ffmpeg_proc(None)
            except Exception:
                pass
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _tail(s: str, n: int = 1500) -> str:
    return s if len(s) <= n else s[-n:]


def _json_extract(text: str) -> dict | None:
    """Pull the first JSON object out of an LLM response.

    Tolerates ```json fences, leading/trailing prose, and multiple objects in
    the same response (picks the first that parses to a dict). Uses
    json.JSONDecoder.raw_decode so we get the first complete object rather
    than a greedy regex match that spans two objects and fails to parse.
    """
    if not text:
        return None
    # Strip code fences first so the regex below sees raw JSON.
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    decoder = json.JSONDecoder()
    # Try every '{' position; raw_decode parses one object starting there.
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, _end = decoder.raw_decode(text[i:])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def parse_margin_pair(margin_str: str) -> tuple[float, float]:
    """'0.6s' or '0.2s,0.6s' -> (pre, post) seconds, clamped >= 0."""
    parts = [p.strip().rstrip("s") for p in str(margin_str).split(",") if p.strip()]
    if not parts:
        return 0.6, 0.6
    try:
        nums = [max(0.0, float(p)) for p in parts]
    except ValueError:
        return 0.6, 0.6
    if len(nums) == 1:
        return nums[0], nums[0]
    return nums[0], nums[1]


def clamp_crop_to_frame(crop_str: str, frame_w: int, frame_h: int) -> tuple[str, tuple[int, int, int, int]]:
    """Clamp a 'w:h:x:y' crop to the frame; force even dims for clean encoding."""
    try:
        parts = [int(float(p.strip())) for p in str(crop_str).split(":")]
        if len(parts) != 4:
            raise ValueError
        w, h, x, y = parts
    except Exception:
        w, h, x, y = 420, 480, 0, max(0, frame_h - 480)
    w = max(64, min(w, frame_w))
    h = max(64, min(h, frame_h))
    x = max(0, min(x, frame_w - w))
    y = max(0, min(y, frame_h - h))
    w -= w % 2
    h -= h % 2
    x = max(0, min(x - x % 2, frame_w - w))
    y = max(0, min(y - y % 2, frame_h - h))
    return f"{w}:{h}:{x}:{y}", (w, h, x, y)


def gameplay_crop_box(frame_w: int, frame_h: int, zoom: float,
                      x0: float) -> tuple[int, int, int, int]:
    """Pixel crop 'w:h:x:y' for the gameplay panel, centered on the gameplay area.

    `x0` is the normalized left edge of the gameplay region (0 = full frame,
    ~0.25 when a solid chat panel occupies the left quarter). The crop is kept
    inside that region so it never pulls in the chat panel.
    """
    x0 = min(0.95, max(0.0, float(x0)))
    zoom = max(1.0, float(zoom))
    reg_x0 = min(int(round(x0 * frame_w)), frame_w - 2)
    reg_w = frame_w - reg_x0
    cw = max(2, min(int(round(reg_w / zoom)), reg_w))
    ch = max(2, min(int(round(frame_h / zoom)), frame_h))
    cw -= cw % 2
    ch -= ch % 2
    cx = reg_x0 + reg_w / 2.0
    cy = frame_h / 2.0
    x = int(round(cx - cw / 2.0))
    y = int(round(cy - ch / 2.0))
    x = max(reg_x0, min(x, frame_w - cw))
    y = max(0, min(y, frame_h - ch))
    x -= x % 2
    y -= y % 2
    return cw, ch, x, y


def _parse_crop_numbers(crop_str: Any) -> tuple[int, int, int, int] | None:
    """Parse 'w:h:x:y' into four ints, or None when it isn't a valid crop."""
    if not isinstance(crop_str, str):
        return None
    try:
        parts = [int(float(p)) for p in crop_str.strip().split(":")]
    except (TypeError, ValueError):
        return None
    if len(parts) != 4 or parts[0] < 2 or parts[1] < 2:
        return None
    return parts[0], parts[1], parts[2], parts[3]


def resolve_gameplay_crop(frame_w: int, frame_h: int, settings: dict) -> str:
    """Return the gameplay crop 'w:h:x:y'.

    An explicit `gameplay_crop` (set by dragging the preview box) wins. When it
    is empty the crop is auto-derived and centered on the gameplay region, which
    is how detection frames a fresh clip.
    """
    explicit = str(settings.get("gameplay_crop") or "").strip()
    if _parse_crop_numbers(explicit):
        cleaned, _ = clamp_crop_to_frame(explicit, frame_w, frame_h)
        return cleaned
    cw, ch, x, y = gameplay_crop_box(
        frame_w, frame_h,
        settings.get("gameplay_zoom", 1.25),
        settings.get("gameplay_x0", 0.0),
    )
    return f"{cw}:{ch}:{x}:{y}"


def probe_duration(path: str) -> float:
    """Media duration in seconds via ffprobe (0.0 on failure)."""
    res = _run([
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        path,
    ])
    try:
        return float(res.stdout.strip()) if res.returncode == 0 else 0.0
    except ValueError:
        return 0.0


def load_wav_16k_mono(wav_path: str) -> np.ndarray:
    """Read a 16kHz mono 16-bit PCM WAV into a 1-D float32 numpy array in [-1, 1]."""
    with wave.open(wav_path, "rb") as wf:
        channels = wf.getnchannels()
        sample_width = wf.getsampwidth()
        sample_rate = wf.getframerate()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)
    if sample_rate != 16000:
        raise ValueError(f"Expected 16000 Hz WAV, got {sample_rate} Hz")
    if sample_width != 2:
        raise ValueError(f"Expected 16-bit PCM (sample_width=2), got {sample_width}")
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    return np.ascontiguousarray(audio)


def _detection_params(settings: dict) -> tuple:
    """Parameters that actually change the silence cut, not the trim range."""
    return (
        settings.get("silence_mode", "speech"),
        str(settings.get("threshold", "-15dB")),
        str(settings.get("silence_margin", "0.6s")),
        float(settings.get("vad_threshold", 0.5)),
        int(settings.get("vad_min_silence_ms", 100)),
        float(settings.get("db_min_silence_s", 0.6)),
    )


def detection_sig(settings: dict) -> tuple:
    """Cache key for the silence-detection result only (excludes trim range)."""
    return _detection_params(settings)


def silence_sig(settings: dict) -> tuple:
    """Cache key for 'which trimming would happen' (detection + trim range)."""
    return _detection_params(settings) + (
        float(settings.get("video_start", 0.0)),
        float(settings.get("video_end", 0.0)),
    )


def export_sig(prepared_input: str, segments, settings: dict) -> tuple:
    """Cache key for 'would these exports differ from last time'."""
    try:
        mtime = os.path.getmtime(prepared_input) if prepared_input else 0.0
    except OSError:
        mtime = 0.0
    return (
        prepared_input,
        tuple((round(s, 3), round(e, 3)) for s, e in segments) if segments else None,
        settings.get("chat_crop", ""),
        float(settings.get("gameplay_zoom", 1.25)),
        float(settings.get("gameplay_x0", 0.0)),
        settings.get("gameplay_crop", ""),
        float(settings.get("video_start", 0.0)),
        float(settings.get("video_end", 0.0)),
        bool(settings.get("gameplay_only", False)),
        bool(settings.get("loudnorm_enabled", True)),
        bool(settings.get("outro_enabled", False)),
        float(settings.get("outro_xfade", 0.5)),
        str(settings.get("outro_path", "")),
        bool(settings.get("extra_16x9", False)),
        mtime,
    )


# ---------------------------------------------------------------------------
# Download & frame extraction
# ---------------------------------------------------------------------------
def download_twitch_clip(url: str) -> str:
    """Download via yt-dlp to a temp file, then atomically rename on success.

    Writing to a temp file first means a failed download doesn't wipe out the
    previously-cached clip — the Re-Render button still works against the old
    file if the user retries with the same URL.
    """
    final = str(DOWNLOADS / "input_clip.mp4")
    tmp = str(DOWNLOADS / "input_clip.mp4.part")
    if os.path.exists(tmp):
        os.remove(tmp)
    cmd = [
        "yt-dlp",
        "-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "-o", tmp,
        url,
    ]
    res = _run(cmd)
    if res.returncode != 0 or not os.path.exists(tmp):
        raise RuntimeError(f"yt-dlp failed: {_tail(res.stderr)}")
    if os.path.exists(final):
        os.remove(final)
    os.rename(tmp, final)
    return final


def _frame_activity(path: str) -> float:
    """Rough 'how much is happening here' score for a small thumbnail.

    Combines contrast, colorfulness and edge energy, and penalizes near-black
    frames so a fade-in / loading screen doesn't win.
    """
    try:
        with Image.open(path).convert("RGB") as img:
            a = np.asarray(img, dtype=np.float32)
    except Exception:
        return float("-inf")
    if a.size == 0:
        return float("-inf")
    gray = a.mean(axis=2)
    brightness = float(gray.mean())
    contrast = float(gray.std())
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    rg = np.abs(r - g)
    yb = np.abs(0.5 * (r + g) - b)
    colorful = float(
        np.sqrt(rg.std() ** 2 + yb.std() ** 2)
        + 0.3 * np.sqrt(rg.mean() ** 2 + yb.mean() ** 2)
    )
    gy, gx = np.gradient(gray)
    edges = float(np.sqrt(gx * gx + gy * gy).mean())
    dark_penalty = 60.0 * max(0.0, 1.0 - brightness / 48.0)
    return contrast + 0.4 * colorful + 3.0 * edges - dark_penalty


def _corner_chat_score(path: str) -> float:
    """How much high-contrast chat-like text sits in the bottom-left corner.

    Many Twitch overlays draw chat as a small floating box in a corner rather
    than a solid side panel. Bright-on-dark text rows there show up as strong
    horizontal edges in a narrow left strip near the bottom, which is what the
    chat crop needs to cover. Scales with the fraction of the strip that is
    'texty', so an empty corner scores ~0.
    """
    try:
        with Image.open(path).convert("RGB") as img:
            a = np.asarray(img, dtype=np.float32)
    except Exception:
        return 0.0
    h, w, _ = a.shape
    if h < 60 or w < 60:
        return 0.0
    strip = a[int(h * 0.70):, : max(8, int(w * 0.30))]
    gray = strip.mean(axis=2)
    # Chat text is much brighter than the dark overlay behind it.
    bright = float((gray > 140).mean())
    gy, _ = np.gradient(gray)
    row_edge = np.abs(gy).mean(axis=1)          # per-row horizontal edge energy
    texty = float((row_edge > 6.0).mean())
    return 100.0 * (0.5 * bright + 0.5 * texty)


def _extract_thumbnails(video_path: str, times: list[float], folder: str) -> list[str]:
    """Extract one small JPEG per timestamp in a single ffmpeg process.

    Multiple inputs/outputs keep the process-spawn cost to one, which matters on
    Windows where starting ffmpeg is the expensive part of frame sampling.
    480px wide keeps chat text large enough for the corner-chat scorer to see
    bright text rows without a second pass.
    """
    if not times:
        return []
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for t in times:
        cmd += ["-ss", f"{t:.3f}", "-i", video_path]
    paths = [os.path.join(folder, f"{i}.jpg") for i in range(len(times))]
    for i, path in enumerate(paths):
        cmd += [
            "-map", f"{i}:v:0", "-frames:v", "1",
            "-vf", "scale=480:-2", "-q:v", "5", path,
        ]
    _run(cmd)
    return paths


def extract_preview_frame(video_path: str, out_png: str | None = None) -> str:
    """Extract a representative, visually active frame.

    Samples a handful of tiny thumbnails across the clip in a single ffmpeg
    process, scores them for brightness/contrast/edges, then extracts the best
    timestamp at full size. The whole sampling pass is ~1s for typical clips.
    """
    if out_png is None:
        out_png = str(DOWNLOADS / "preview_frame.png")
    if os.path.exists(out_png):
        os.remove(out_png)
    duration = probe_duration(video_path)

    best_t: float | None = None
    best_score = float("-inf")
    scored: list[tuple[float, float]] = []       # (total score, t) — top-3 saved
    if duration > 0.5:
        fractions = (0.12, 0.25, 0.38, 0.5, 0.62, 0.75, 0.88)
        times = sorted({round(duration * f, 3) for f in fractions})
        with tempfile.TemporaryDirectory(prefix="clip_frame_") as tmp:
            for t, thumb in zip(times, _extract_thumbnails(video_path, times, tmp)):
                if not os.path.exists(thumb):
                    continue
                # Chat-anchored scoring: a frame where corner chat is visible
                # gives the crop detector real text to measure, instead of the
                # busiest gameplay moment whose chat box may be empty.
                score = _corner_chat_score(thumb)
                tie = _frame_activity(thumb) / 1e6  # tiny tie-break among equals
                total = score + tie
                scored.append((total, t))
                if total > best_score:
                    best_score, best_t = total, t

    # Save the top-3 frames full-res for the layout vote in
    # auto_detect_layout_from_frame (widest corner-chat box wins).
    try:
        frames_dir = DOWNLOADS / "preview_frames"
        if frames_dir.is_dir():
            for p in frames_dir.glob("*.png"):
                p.unlink()
        top3 = sorted(scored, reverse=True)[:3]
        if len(top3) > 1:
            frames_dir.mkdir(exist_ok=True)
            for i, (_, t) in enumerate(top3, start=1):
                _run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.3f}",
                      "-i", video_path, "-frames:v", "1", str(frames_dir / f"{i}.png")])
    except Exception:
        pass  # voting is an optimization; single-frame detection still works

    seeks: list[str] = []
    if best_t is not None:
        seeks.append(f"{best_t:.3f}")
    if duration >= 4.0:
        seeks.append("3.000")
    seeks.append("0.000")

    last_res = None
    seen: set[str] = set()
    for s in seeks:
        if s in seen:
            continue
        seen.add(s)
        res = _run(["ffmpeg", "-y", "-ss", s, "-i", video_path, "-frames:v", "1", out_png])
        last_res = res
        if res.returncode == 0 and os.path.exists(out_png) and os.path.getsize(out_png) > 0:
            return out_png
    raise RuntimeError(f"Could not extract a preview frame: {_tail(last_res.stderr if last_res else '')}")


# ---------------------------------------------------------------------------
# Silero VAD via ONNX Runtime (no torch dependency)
# ---------------------------------------------------------------------------
class SileroVAD:
    """Minimal ONNX Runtime wrapper for the official Silero VAD model (16 kHz).

    Inference pattern replicated from silero-vad's OnnxWrapper: 512-sample
    (32 ms) chunks at 16 kHz, a 64-sample running context, and a (2,1,128)
    LSTM state carried between chunks. Reset state between independent clips.
    """

    SAMPLE_RATE = 16000
    CHUNK = 512          # samples per inference call at 16 kHz
    CONTEXT = 64         # running context samples prepended to each chunk
    STATE_SHAPE = (2, 1, 128)

    def __init__(self, model_path: str):
        try:
            import onnxruntime as ort
        except ImportError as e:
            raise RuntimeError(
                "onnxruntime is not installed. Run `uv sync` to install it, "
                "or switch silence_mode to 'db' (which uses ffmpeg only)."
            ) from e
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self.session = ort.InferenceSession(
            model_path, providers=["CPUExecutionProvider"], sess_options=opts
        )
        self.reset_states()

    def reset_states(self) -> None:
        self._state = np.zeros(self.STATE_SHAPE, dtype=np.float32)
        self._context = np.zeros((1, self.CONTEXT), dtype=np.float32)

    def _prob(self, chunk: np.ndarray) -> float:
        """Speech probability for one 512-sample chunk."""
        x = chunk.reshape(1, -1).astype(np.float32)
        x = np.concatenate([self._context, x], axis=1)
        out, self._state = self.session.run(None, {
            "input": x,
            "state": self._state,
            "sr": np.array(self.SAMPLE_RATE, dtype=np.int64),
        })
        self._context = x[:, -self.CONTEXT:]
        return float(np.asarray(out).reshape(-1)[0])

    def speech_timestamps(self, audio: np.ndarray, threshold: float = 0.5,
                          min_silence_duration_ms: int = 100,
                          speech_pad_ms: int = 30,
                          return_probs: bool = False):
        """Return list of {'start','end'} in samples. Mirrors silero-vad's
        helper. With return_probs=True, also returns the raw per-chunk
        voice probabilities (for calibration)."""
        self.reset_states()
        num_samples = len(audio)
        # Pad the last chunk so we don't drop the tail.
        pad = self.CHUNK - (num_samples % self.CHUNK) if num_samples % self.CHUNK else 0
        if pad:
            audio = np.concatenate([audio, np.zeros(pad, dtype=np.float32)])

        probs = [self._prob(audio[i:i + self.CHUNK])
                 for i in range(0, len(audio), self.CHUNK)]
        window_samples = self.CHUNK  # 32 ms per prob
        min_silence_samples = int(self.SAMPLE_RATE * min_silence_duration_ms / 1000)
        pad_samples = int(self.SAMPLE_RATE * speech_pad_ms / 1000)

        segments: list[dict] = []
        current_start = None
        silence_counter = 0
        for i, p in enumerate(probs):
            t = i * window_samples
            if p >= threshold:
                if current_start is None:
                    current_start = max(0, t - pad_samples)
                silence_counter = 0
            else:
                if current_start is not None:
                    silence_counter += window_samples
                    if silence_counter >= min_silence_samples:
                        end = min(num_samples, t - silence_counter + window_samples + pad_samples)
                        if end > current_start:
                            segments.append({"start": current_start, "end": end})
                        current_start = None
                        silence_counter = 0
        # Close a trailing open segment.
        if current_start is not None:
            segments.append({"start": current_start, "end": min(num_samples, len(audio) + pad_samples)})
        if return_probs:
            return segments, probs
        return segments


def ensure_vad_model() -> str:
    """Download the Silero VAD ONNX model on first use; cache it in models/."""
    if SILERO_VAD_PATH.exists() and SILERO_VAD_PATH.stat().st_size > 1_000_000:
        return str(SILERO_VAD_PATH)
    print(f"Downloading Silero VAD model to {SILERO_VAD_PATH} …", file=sys.stderr)
    tmp = SILERO_VAD_PATH.with_suffix(".onnx.part")
    try:
        urllib.request.urlretrieve(SILERO_VAD_URL, str(tmp))
        if tmp.stat().st_size < 1_000_000:
            raise RuntimeError(f"Downloaded model too small ({tmp.stat().st_size} bytes); URL may be wrong.")
        tmp.replace(SILERO_VAD_PATH)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise
    return str(SILERO_VAD_PATH)


def get_vad_model() -> SileroVAD:
    global _VAD_MODEL
    if _VAD_MODEL is None:
        _VAD_MODEL = SileroVAD(ensure_vad_model())
    return _VAD_MODEL


# ---------------------------------------------------------------------------
# Silence / speech trimming — both modes produce keep-segments for the
# single-encode export pipeline. No intermediate files, no double encode.
# ---------------------------------------------------------------------------
def _segments_from_silences(silences: list[tuple[float, float]], duration: float,
                            pre_pad: float, post_pad: float) -> list[tuple[float, float]]:
    """Invert a list of silent (start,end) ranges into kept speech ranges,
    applying lead-in/out padding. Silences are clamped to [0, duration]."""
    keep: list[tuple[float, float]] = []
    cursor = 0.0
    for s_start, s_end in silences:
        s_start = max(0.0, min(s_start, duration))
        s_end = max(0.0, min(s_end, duration))
        seg_end = min(s_start + pre_pad, duration)
        if seg_end - cursor > 0.05:
            keep.append((cursor, seg_end))
        if s_end >= duration - 1e-6:
            # Silence runs to the end of file — no speech follows, so the
            # post-pad must not fabricate a phantom keep-sliver after it.
            return keep
        cursor = max(s_end - post_pad, seg_end)
    if duration - cursor > 0.05:
        keep.append((cursor, duration))
    return keep


def calibrate_vad_threshold(probs: list[float], lo: float = 0.2, hi: float = 0.8,
                            default: float = 0.5) -> float:
    """Pick a VAD threshold at the natural split of the voice-probability
    distribution.

    Stream audio is bimodal: silence sits near 0.0-0.2, speech near 0.7-1.0.
    Search every candidate split and take the one maximizing the gap between
    the two groups' means (Otsu-like, cheap). Clamped to [lo, hi]; flat or
    degenerate distributions fall back to `default`.
    """
    if not probs:
        return default
    xs = sorted(float(p) for p in probs)
    if xs[-1] - xs[0] < 0.05:          # no signal at all
        return default
    best_t, best_score = default, -1.0
    # candidate thresholds between consecutive distinct values
    for i in range(1, len(xs)):
        if xs[i] - xs[i - 1] < 1e-9:
            continue
        t = (xs[i - 1] + xs[i]) / 2
        lo_g = [p for p in xs if p < t]
        hi_g = [p for p in xs if p >= t]
        if not lo_g or not hi_g:
            continue
        # require both groups to have real mass (5%+)
        if len(lo_g) < len(xs) * 0.05 or len(hi_g) < len(xs) * 0.05:
            continue
        score = (sum(hi_g) / len(hi_g)) - (sum(lo_g) / len(lo_g))
        if score > best_score:
            best_score = score
            best_t = t
    return max(lo, min(hi, best_t))


def pad_segments(ts: list[dict], head_pad: float, tail_pad: float,
                 sample_rate: int = 16000) -> list[tuple[float, float]]:
    """Convert sample-domain VAD windows to seconds with asymmetric padding."""
    out: list[tuple[float, float]] = []
    for seg in ts:
        s = max(0.0, seg["start"] / sample_rate - head_pad)
        e = seg["end"] / sample_rate + tail_pad
        if e - s >= 0.05:
            out.append((s, e))
    return out


def sensitivity_to_threshold(sens: float) -> float:
    """Map the 0-100 sensitivity slider onto the VAD threshold.

    High sensitivity (keep more speech) = lower threshold.
    sens 0 -> 0.85 (strict), 50 -> 0.50 (default), 100 -> 0.15 (keep all).
    """
    sens = max(0.0, min(100.0, float(sens)))
    return round(0.85 - (sens / 100.0) * 0.70, 3)


def threshold_to_sensitivity(threshold: float) -> int:
    """Inverse of sensitivity_to_threshold, rounded to whole slider points."""
    threshold = max(0.15, min(0.85, float(threshold)))
    return int(round((0.85 - threshold) / 0.70 * 100.0))


def migrate_threshold_settings(settings: dict) -> dict:
    """One-time migration: derive vad_threshold from silence_sensitivity when
    missing (old sessions), so the threshold is always a stored number."""
    try:
        float(settings.get("vad_threshold"))
    except (TypeError, ValueError):
        settings["vad_threshold"] = sensitivity_to_threshold(
            settings.get("silence_sensitivity", 50))
    # Merge-gap default bump 0.6 -> 1.0 (2026-11-28): a stored 0.6 is the old
    # default, not a deliberate choice — migrate it once. Any other value
    # (0.4, 1.5, …) was set deliberately and survives.
    if float(settings.get("silence_merge_gap", 0.0) or 0.0) == 0.6:
        settings["silence_merge_gap"] = DEFAULT_SETTINGS["silence_merge_gap"]
    return settings


def merge_segments(segs: list[tuple[float, float]], gap: float) -> list[tuple[float, float]]:
    """Merge keep-windows separated by less than `gap` seconds."""
    out: list[tuple[float, float]] = []
    for s, e in segs:
        if out and s <= out[-1][1] + gap:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def pool_probs_max(probs: list[float], buckets: int = 600) -> list[float]:
    """Max-pool per-frame voice probabilities into display buckets.

    Max (not mean) so a voice spike inside a mostly-silent bucket stays
    visible on the timeline curve — the mean dilutes it into 'silence' and
    the threshold editor then cuts real speech.
    """
    n = len(probs)
    if n == 0:
        return []
    if n <= buckets:
        return [float(p) for p in probs]
    out = []
    step = n / buckets
    for b in range(buckets):
        i0 = int(b * step)
        i1 = max(i0 + 1, int((b + 1) * step))
        out.append(float(max(probs[i0:i1])))
    return out


def threshold_probs_to_segments(probs: list[float], threshold: float,
                                settings: dict) -> list[tuple[float, float]]:
    """Turn a raw per-32ms-frame probability array into keep-segments.

    This is the single source of truth shared by the engine and the
    threshold preview: frames >= threshold are speech, then the same
    padding/merging as detection. `probs[i]` covers seconds
    [i*0.032, (i+1)*0.032) (silero CHUNK=512 @ 16kHz).
    """
    frame_s = 512 / 16000  # 0.032s
    min_sil = int(settings.get("vad_min_silence_ms", 100))
    min_sil_frames = max(1, int(min_sil / 1000 / frame_s))
    head = float(settings.get("silence_head_pad", 0.16))
    tail = float(settings.get("silence_tail_pad", 0.2))
    gap = float(settings.get("silence_merge_gap", 0.6))
    speech_pad = int(0.03 / frame_s)  # mirror silero's 30ms speech pad

    # Build raw speech runs (frames >= threshold), allowing <= min_sil silence inside.
    segs: list[tuple[int, int]] = []  # frame indices, inclusive-exclusive
    cur_start = None
    sil = 0
    for i, p in enumerate(probs):
        if p >= threshold:
            if cur_start is None:
                cur_start = i
            sil = 0
        else:
            if cur_start is not None:
                sil += 1
                if sil >= min_sil_frames:
                    e = i - sil + 1
                    segs.append((cur_start, e))
                    cur_start = None
                    sil = 0
    if cur_start is not None:
        segs.append((cur_start, len(probs)))  # trailing run closes at array end

    out = []
    n_frames = len(probs)
    for s, e in segs:
        s_t = max(0.0, s * frame_s - head - speech_pad * frame_s)
        e_t = (e * frame_s if e < n_frames else n_frames * frame_s) + tail + speech_pad * frame_s * (1 if e < n_frames else 0)
        if e_t - s_t >= 0.05:
            out.append((s_t, e_t))
    return merge_segments(out, gap)


def detect_segments(input_path: str, settings: dict) -> tuple[list[tuple[float, float]] | None, str]:
    """Dispatch to the configured VAD engine. Unknown engines fall back to silero."""
    engine = str(settings.get("vad_engine") or "silero").lower()
    if engine == "ina":
        try:
            segs = _ina_segments(input_path, settings)
            if not segs:
                return None, "inaSpeechSegmenter found no speech; keeping full clip."
            total = sum(e - s for s, e in segs)
            return segs, f"ina kept {len(segs)} speech segment(s) totaling {total:.1f}s."
        except ImportError:
            pass  # library missing -> silero fallback
    return _silero_segments(input_path, settings, settings.get("silence_margin", "0.6/0.6"))


_INA_MODEL = None


def _ina_load_segmenter():
    """Lazy loader for the inaSpeechSegmenter (tests patch this)."""
    from inaSpeechSegmenter import Segmenter

    # Real signature (inaSpeechSegmenter 0.8.x): vad_engine, detect_gender,
    # ffmpeg, batch_size, energy_ratio. 'smn' = speech-music-noise VAD.
    return Segmenter(vad_engine="smn", detect_gender=False)


def _ina_segments(input_path: str, settings: dict) -> list[tuple[float, float]]:
    """Speech detection via inaSpeechSegmenter (CNN). Returns sorted, clamped
    (s, e) tuples of speech regions (speech labels only)."""
    global _INA_MODEL
    if _INA_MODEL is None:
        _INA_MODEL = _ina_load_segmenter()
    head = float(settings.get("vad_head_pad", 0.16))
    tail = float(settings.get("vad_tail_pad", 0.2))
    out = []
    for region in _INA_MODEL(input_path):
        # inaSpeechSegmenter yields (label, start, end) tuples.
        label, rs, re = region[0], float(region[1]), float(region[2])
        if label not in ("speech", "female", "male"):
            continue
        s = max(0.0, rs - head)
        e = re + tail
        if e - s >= 0.05:
            out.append((s, e))
    return merge_segments(sorted(out), float(settings.get("vad_merge_gap", 0.6)))


def _silero_segments(input_path: str, settings: dict, margin: str) -> tuple[list[tuple[float, float]] | None, str]:
    """Speech-mode: Silero VAD (ONNX, CPU) -> keep-segments."""
    wav_path = str(DOWNLOADS / "vad_16k_mono.wav")
    res = _run([
        "ffmpeg", "-y", "-i", input_path,
        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-vn", wav_path,
    ])
    if res.returncode != 0 or not os.path.exists(wav_path):
        raise RuntimeError(f"VAD audio prep failed: {_tail(res.stderr)}")

    model = get_vad_model()
    audio = load_wav_16k_mono(wav_path)

    # Single source of truth: vad_threshold (set by the slider, the timeline
    # editor, or calibration). No silent sensitivity derivation here.
    threshold = float(settings.get("vad_threshold") or 0.5)

    _, probs = model.speech_timestamps(audio, return_probs=True)
    segs = threshold_probs_to_segments(probs, threshold, settings)
    if not segs:
        return None, "No speech detected by Silero VAD; keeping full clip."

    total = sum(e - s for s, e in segs)
    return segs, f"VAD kept {len(segs)} speech segment(s) totaling {total:.1f}s."


def _ffmpeg_db_segments(input_path: str, settings: dict, margin: str) -> tuple[list[tuple[float, float]] | None, str]:
    """dB-mode: ffmpeg silencedetect -> keep-segments. No external auto-editor."""
    threshold = str(settings.get("threshold", "-15dB"))
    min_silence = float(settings.get("db_min_silence_s", 0.6))
    # -vn skips video decoding (fast); silencedetect only needs audio.
    res = _run([
        "ffmpeg", "-hide_banner", "-nostats", "-vn",
        "-i", input_path,
        "-af", f"silencedetect=noise={threshold}:d={min_silence}",
        "-f", "null", "-",
    ])
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg silencedetect failed: {_tail(res.stderr)}")
    log = res.stderr
    starts = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", log)]
    ends = [float(x) for x in re.findall(r"silence_end: (-?[\d.]+)", log)]
    # A clip ending in silence may emit a silence_start with no matching end.
    dur = probe_duration(input_path)
    if len(starts) > len(ends):
        ends += [dur] * (len(starts) - len(ends))
    # Clamp negative starts (leading silence reports -0.0x) and ends past EOD.
    duration = dur or probe_duration(input_path)
    starts = [max(0.0, s) for s in starts]
    ends = [min(duration, e) for e in ends]

    if not starts:
        return None, f"No silence above {threshold} for >= {min_silence}s; keeping full clip."

    silences = list(zip(starts, ends))
    duration = duration or ends[-1]
    pre, post = parse_margin_pair(margin)
    segs = _segments_from_silences(silences, duration, pre, post)
    if not segs:
        return None, "All-silent clip detected; keeping full clip."
    removed = duration - sum(e - s for s, e in segs)
    return segs, f"ffmpeg dB trim: {len(segs)} segment(s), removed {removed:.1f}s of silence ({threshold})."


def _apply_video_range(segments, settings: dict, raw_file: str = ""):
    """Clamp keep-segments to the user's overall trim range.

    `video_start`/`video_end` (seconds; 0 means 'unset') define the outer
    bounds of the final clip. Segments outside the range are dropped and the
    rest are clipped to it. `None` segments (no trim info) pass through.
    """
    if not segments:
        return segments
    try:
        start = float(settings.get("video_start", 0.0) or 0.0)
    except (TypeError, ValueError):
        start = 0.0
    try:
        end = float(settings.get("video_end", 0.0) or 0.0)
    except (TypeError, ValueError):
        end = 0.0
    if end <= 0 and raw_file:
        try:
            end = probe_duration(raw_file)
        except Exception:
            end = 0.0
    if end <= 0:
        end = None
    out = []
    for seg in segments:
        try:
            s, e = seg
        except Exception:
            continue
        s, e = float(s), float(e)
        if start > 0:
            s = max(s, start)
        if end is not None:
            e = min(e, end)
        if e - s >= 0.05:
            out.append((s, e))
    return out if out else None


def _coerce_segments(value) -> list[tuple[float, float]] | None:
    """Normalize a stored manual_segments value into a list of (s,e) tuples."""
    if not isinstance(value, list):
        return None
    out = []
    for item in value:
        try:
            s, e = item
        except Exception:
            continue
        try:
            s, e = float(s), float(e)
        except (TypeError, ValueError):
            continue
        if e - s >= 0.05:
            out.append((s, e))
    return out or None


def resolve_effective_segments(auto_segments, settings: dict, raw_file: str = ""):
    """Combine auto detection, manual edits and the overall trim range.

    Manual `manual_segments` wins when present; otherwise the auto-detected
    segments are used. The result is always clamped to `video_start`/`video_end`.
    """
    manual = _coerce_segments(settings.get("manual_segments"))
    if manual is not None:
        segs = _apply_video_range(manual, settings, raw_file)
        if segs:
            return segs
    return _apply_video_range(auto_segments, settings, raw_file)


def prepare_input(raw_file: str, settings: dict) -> tuple[str, list[tuple[float, float]] | None, str]:
    """Decide what to feed the exporter.

    Returns (input_for_export, segments, message):
      * speech mode -> (raw_file, segments, msg); segments may be None.
        The exporter folds segments into its filter_complex, so the input
        is always the original raw file.
      * db mode -> (raw_file, segments, msg); same single-encode pipeline,
        segments derived from ffmpeg silencedetect. No intermediate file.
    """
    mode = settings.get("silence_mode", "speech")
    margin = str(settings.get("silence_margin", "0.6s"))
    if mode == "db":
        segments, msg = _ffmpeg_db_segments(raw_file, settings, margin)
    else:
        segments, msg = detect_segments(raw_file, settings)
    segments = _apply_video_range(segments, settings, raw_file)
    return raw_file, segments, msg


# ---------------------------------------------------------------------------
# Export (single encode per output)
# ---------------------------------------------------------------------------
def loudnorm_chain(enabled: bool, has_audio_map: bool) -> str:
    """Audio filter fragment appended to an encode chain when loudnorm is on.

    Targets streaming-platform loudness (Spotify/TikTok normalize around
    -14 LUFS); TP=-1.5 keeps true peaks below clipping after the boost.
    """
    if not enabled or not has_audio_map:
        return ""
    return ",loudnorm=I=-14:TP=-1.5:LRA=11"


@lru_cache(maxsize=32)
def _probe_has_audio(path: str) -> bool:
    """True when the file has at least one audio stream (cached)."""
    r = _run(["ffprobe", "-v", "error", "-select_streams", "a",
              "-show_entries", "stream=index", "-of", "json", str(path)])
    try:
        streams = json.loads(r.stdout or "{}").get("streams") or []
        return bool(streams)
    except ValueError:
        return False


@lru_cache(maxsize=32)
def _outro_duration(path: str) -> float:
    """Cached duration of an outro/intro asset (seconds; 0.0 unknown)."""
    return _probe_duration(path)


def _probe_duration(path: str) -> float:
    """Media duration in seconds via ffprobe; 0.0 when unknown."""
    r = _run(["ffprobe", "-v", "error", "-show_entries",
              "format=duration", "-of", "json", str(path)])
    try:
        return float(json.loads(r.stdout or "{}")
                     .get("format", {}).get("duration") or 0.0)
    except (ValueError, TypeError):
        return 0.0


def _outro_video_branch(input_idx: int, w: int, h: int, label: str) -> str:
    """Scale+center-crop an outro input to wxh, normalized for xfade."""
    return (f"[{input_idx}:v]scale={w}:{h}:force_original_aspect_ratio=increase,"
            f"crop={w}:{h},fps=30,settb=AVTB,setsar=1[{label}];")


def _filter_16_9(segments, loudnorm: bool = True,
                 intro: str | None = None, xfade: float = 0.5) -> str | None:
    """filter_complex for the 16:9 output, or None to stream-copy.

    With `intro`, the outro asset leads: intro -> xfade -> content.
    Requires one extra `-i <intro>` input at index 1 in the command.
    """
    if not segments and not intro:
        return None
    parts, inputs = [], []
    for i, (s, e) in enumerate(segments or []):
        parts.append(
            f"[0:v]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS[v{i}];"
            f"[0:a]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS,"
            f"anull{loudnorm_chain(loudnorm, True)}[a{i}];"
        )
        inputs.append(f"[v{i}][a{i}]")
    graph = "".join(parts) + "".join(inputs) + f"concat=n={len(segments or [])}:v=1:a=1[vseg][aout]"
    if not intro:
        return graph.replace("[vseg]", "[vout]", 1)
    idur = _outro_duration(intro)
    off = max(0.0, idur - xfade)
    parts = [_outro_video_branch(1, 1920, 1080, "io")]
    if not segments:
        graph = ("[0:v]scale=1920:1080:force_original_aspect_ratio=increase,"
                 "crop=1920:1080,fps=30,settb=AVTB,setsar=1[vmain];"
                 "[0:a]aformat=sample_rates=48000:channel_layouts=stereo[amain]")
        if _probe_has_audio(intro):
            parts.append("[1:a]aformat=sample_rates=48000:channel_layouts=stereo[ia];")
            return (
                "".join(parts)
                + graph
                + f";[ia][amain]acrossfade=d={xfade}:c1=tri:c2=tri[aout]"
                + f";[io][vmain]xfade=transition=fade:duration={xfade}:offset={off:.3f}[vout]"
            )
        return (
            "".join(parts) + graph
            + f";[io][vmain]xfade=transition=fade:duration={xfade}:offset={off:.3f}[vout]"
            + ";[amain]anull[aout]"
        )
    if _probe_has_audio(intro):
        parts.append(f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo[ia];")
        audio = f"[ia][aout]acrossfade=d={xfade}:c1=tri:c2=tri[aout]"
    else:
        audio = "anullsrc=channel_layout=stereo:sample_rate=48000[ia];[ia][amain]concat=n=2:v=0:a=1[aout]"
    # normalize the concat content to 1920x1080 (xfade requires equal sizes)
    graph += (
        ";[vseg]scale=1920:1080:force_original_aspect_ratio=increase,"
        "crop=1920:1080,fps=30,settb=AVTB,setsar=1[vmain];"
        + f"[io][vmain]xfade=transition=fade:duration={xfade}:offset={off:.3f}[vout];"
    )
    return "".join(parts) + graph + audio


def _filter_9_16(segments, chat_crop: str, gameplay_crop: str | None, zoom: float,
                 gameplay_only: bool = False, loudnorm: bool = True,
                 outro: str | None = None, xfade: float = 0.5,
                 content_dur: float = 0.0, input_path: str | None = None) -> str:
    """filter_complex for the 9:16 output.

    Stacked mode (default): chat crop scaled to 1080x480 on top, gameplay
    crop scaled to 1080x1440 below, vstacked. gameplay_only=True drops the
    chat branch entirely and scales the gameplay crop to fill 1080x1920.
    Both modes put loudness-normalized audio on [a] when loudnorm is set.

    With `outro`, the asset is stitched onto the END with a crossfade
    (center-cropped to 1080x1920). Requires one extra `-i <outro>` input
    at index 1; `content_dur` is the trimmed content duration used as the
    xfade offset.
    """
    # Absolute gameplay crop keeps the chat panel out and centers on the game;
    # fall back to a centered zoom if frame dimensions were unavailable.
    gcrop = (f"crop={gameplay_crop}" if gameplay_crop
             else f"crop=iw/{zoom}:ih/{zoom}:(iw-ow)/2:(ih-oh)/2")
    ln = loudnorm_chain(loudnorm, True)
    input_ref = [input_path]
    def with_outro(graph: str, has_audio_graph: bool) -> str:
        """Stitch the outro onto the tail of a completed 9:16 graph.

        graph must end with terminal [v] (video) and, when has_audio_graph,
        also carry audio through a labeled [a]. The outro input is at index 1.
        """
        if not outro:
            return graph
        off = max(0.0, (content_dur or 0.0) - xfade)
        head = _outro_video_branch(1, 1080, 1920, "oo")
        base = graph.replace("[v];", "[vmain];", 1)
        if "[vmain]" not in base:
            base = base.replace("[v]", "[vmain]", 1)
        sep = "" if base.rstrip().endswith(";") else ";"
        video = base + sep + f"[vmain]fps=30,settb=AVTB[vmain2];[vmain2][oo]xfade=transition=fade:duration={xfade}:offset={off:.3f}[v]"
        _probe_has_audio_input = _probe_has_audio(input_ref[0])
        if _probe_has_audio(outro):
            head += "[1:a]aformat=sample_rates=48000:channel_layouts=stereo[oa];"
            if has_audio_graph:
                # Content first, fading INTO the outro — same order as the
                # video xfade below. (acrossfade's FIRST input plays first.)
                video += f";[a][oa]acrossfade=d={xfade}:c1=tri:c2=tri[a]"
            elif _probe_has_audio_input:  # content carries audio; fade into it
                head += "[0:a]aformat=sample_rates=48000:channel_layouts=stereo[amain];"
                video += f";[amain][oa]acrossfade=d={xfade}:c1=tri:c2=tri[a]"
            else:
                # silent source: outro audio becomes the whole track
                video += ";[oa]anull[a]"
        elif has_audio_graph:
            head += "anullsrc=channel_layout=stereo:sample_rate=48000[oa];"
            video += ";[oa][a]concat=n=2:v=0:a=1[a]"
        # no-audio outro + no segments: leave audio to -map 0:a? in cmd
        return head + video

    if gameplay_only:
        if segments:
            parts, vids, audios = [], [], []
            for i, (s, e) in enumerate(segments):
                parts.append(
                    f"[0:v]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS,"
                    f"{gcrop},"
                    f"scale=1080:1920:force_original_aspect_ratio=increase,"
                    f"crop=1080:1920,setsar=1[b{i}];"
                    f"[0:a]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS[a{i}];"
                )
                vids.append(f"[b{i}]")
                audios.append(f"[a{i}]")
            return with_outro(
                "".join(parts)
                + "".join(vids) + f"concat=n={len(segments)}:v=1:a=0[v];"
                + "".join(audios)
                + f"concat=n={len(segments)}:v=0:a=1{ln}[a]",
                True)
        return with_outro(
            f"[0:v]{gcrop},"
            f"scale=1080:1920:force_original_aspect_ratio=increase,"
            f"crop=1080:1920,setsar=1[v]",
            False)
    if segments:
        parts, vstacks, audios = [], [], []
        for i, (s, e) in enumerate(segments):
            parts.append(
                f"[0:v]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS,"
                f"crop={chat_crop},"
                f"scale=1080:480:force_original_aspect_ratio=increase,"
                f"crop=1080:480:(iw-1080)/2:(ih-480),setsar=1[t{i}];"
                f"[0:v]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS,"
                f"{gcrop},"
                f"scale=1080:1440:force_original_aspect_ratio=increase,"
                f"crop=1080:1440,setsar=1[b{i}];"
                f"[t{i}][b{i}]vstack=inputs=2,setsar=1[s{i}];"
                f"[0:a]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS[a{i}];"
            )
            vstacks.append(f"[s{i}]")
            audios.append(f"[a{i}]")
        return with_outro(
            "".join(parts)
            + "".join(vstacks) + f"concat=n={len(segments)}:v=1:a=0[v];"
            + "".join(audios)
            + f"concat=n={len(segments)}:v=0:a=1{ln}[a]",
            True)
    return with_outro(
        f"[0:v]crop={chat_crop},"
        f"scale=1080:480:force_original_aspect_ratio=increase,"
        f"crop=1080:480:(iw-1080)/2:(ih-480),setsar=1[top];"
        f"[0:v]{gcrop},"
        f"scale=1080:1440:force_original_aspect_ratio=increase,"
        f"crop=1080:1440,setsar=1[bot];"
        f"[top][bot]vstack=inputs=2,scale=1080:1920,setsar=1[v]",
        False)


# ---------------------------------------------------------------------------
# Overlay text (title + captions) — drawtext filter builders
# ---------------------------------------------------------------------------
def escape_drawtext(s: str) -> str:
    """Escape text for use inside a *single-quoted* drawtext option value.

    ffmpeg unescapes filter arguments in two passes: first the filtergraph
    tokenizer, then the option-value tokenizer (ffmpeg-utils "Quoting and
    escaping"). Inside a single-quoted region a backslash is literal and the
    first apostrophe ends the quote — so a literal apostrophe must be emitted
    as an escaped backslash followed by an escaped apostrophe (\\' at the
    option layer, which the graph layer delivers intact inside quotes), and a
    literal backslash as an escaped backslash. Colons and percent only need
    escaping at the option layer, which the quotes already provide — but
    escaping them keeps the value safe if quoting ever changes.
    """
    return (str(s)
            .replace("\\", "\\\\")
            .replace("'", "\\\\'")
            .replace(":", "\\:")
            .replace("%", "\\%"))


def escape_fontfile(path: str) -> str:
    """Windows font path -> drawtext-safe form (forward slashes, escaped colon)."""
    return escape_drawtext(str(path).replace("\\", "/"))


_FONT_DIRS = [
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts"),
    r"C:\Windows\Fonts",
    # Linux (WSL/native): user + system font dirs
    os.path.expanduser("~/.local/share/fonts"),
    os.path.expanduser("~/.fonts"),
    "/usr/share/fonts/truetype/msttcorefonts",
    "/usr/share/fonts",
]
_DEFAULT_FONTS = ["Dortmund-ExtraBold.otf", "impact.ttf", "Impact.ttf"]
# Linux fallbacks when the preferred faces aren't installed (bold sans that
# reads well as a title): DejaVu is present on nearly every distro.
_LINUX_FALLBACKS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]


def resolve_font(path: str = "") -> str:
    """Absolute path of the font file to burn in.

    An explicit `path` wins (returned as-is when it exists). Otherwise the
    defaults are tried in order: Dortmund-ExtraBold (the preferred title
    face) then Impact, across the user and system font directories.
    """
    if path:
        if os.path.exists(path):
            return path
        raise RuntimeError(f"Configured overlay font not found: {path}")
    for name in _DEFAULT_FONTS:
        for d in _FONT_DIRS:
            p = os.path.join(d, name)
            if os.path.exists(p):
                return p
    # Linux: no Dortmund/Impact installed — use a distro-provided bold face.
    for p in _LINUX_FALLBACKS:
        if os.path.exists(p):
            return p
    raise RuntimeError(
        "No usable font found. Searched: " + "; ".join(_FONT_DIRS)
        + " for " + ", ".join(_DEFAULT_FONTS)
    )


def list_fonts() -> list[dict]:
    """Enumerate installed .ttf/.otf fonts for the UI font selector."""
    seen: dict[str, dict] = {}
    for d in _FONT_DIRS:
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            if not name.lower().endswith((".ttf", ".otf")):
                continue
            stem = os.path.splitext(name)[0]
            if stem.lower() in seen:
                continue
            seen[stem.lower()] = {"name": stem, "path": os.path.join(d, name)}
    return sorted(seen.values(), key=lambda f: f["name"].lower())


def _textfile(text: str) -> str:
    """Write drawtext content to a temp file and return its escaped path.

    ffmpeg's two-pass unescaping makes apostrophes inside quoted option
    values a minefield (an escaped quote ends the quote at the graph layer).
    textfile= carries the text verbatim — no escaping of the content at all —
    which is what ffmpeg's own docs recommend for arbitrary text.
    """
    fd, path = tempfile.mkstemp(prefix="drawtext_", suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    # A path containing an escaped drive colon (C\:/...) must be single-quoted
    # or the filtergraph parser chokes on it (verified by bisecting ffmpeg).
    return f"'{escape_fontfile(path)}'"


def _safe_color(val: str) -> str:
    """Validate a drawtext fontcolor; anything but #rrggbb → white."""
    import re
    val = str(val or "")
    return val if re.fullmatch(r"#[0-9a-fA-F]{6}", val) else "white"


@lru_cache(maxsize=8)
def voice_probs(path: str, buckets: int = 600) -> list[float]:
    """Voice-probability per bucket (0..1) for the threshold editor overlay.

    Runs silero over the file (32ms frames) and mean-pools the per-frame
    probability into `buckets`. Cached per (path, buckets).
    """
    audio = load_wav_16k_mono(ensure_caption_audio(path))
    model = get_vad_model()
    _, probs = model.speech_timestamps(
        audio, return_probs=True,
    )
    if not probs:
        return [0.0] * buckets
    p = np.asarray(probs, dtype=np.float32)
    frame = 0.032  # silero CHUNK = 512 samples @16k = 32ms
    total = len(audio) / 16000.0
    out = np.zeros(buckets, dtype=np.float32)
    for i in range(buckets):
        s = i / buckets * total
        e = (i + 1) / buckets * total
        a = int(s / frame)
        b = max(a + 1, int(e / frame))
        out[i] = float(p[a:b].mean()) if b > a else 0.0
    return out.tolist()


def audio_peaks(path: str, buckets: int = 600) -> list[float]:
    """Normalized loudness per bucket (0..1) for timeline shading.

    Decodes mono 16 kHz through ffmpeg and RMS-pools. Cached per
    (path, buckets) so scrubbing the timeline re-fetches for free.
    """
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path,
         "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
        capture_output=True, timeout=120,
    )
    if out.returncode != 0 or not out.stdout:
        return [0.0] * buckets
    audio = np.frombuffer(out.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    if len(audio) == 0:
        return [0.0] * buckets
    step = len(audio) / buckets
    peaks = np.zeros(buckets, dtype=np.float32)
    for i in range(buckets):
        a = int(i * step)
        b = max(a + 1, int((i + 1) * step))
        seg = audio[a:b]
        peaks[i] = float(np.sqrt(np.mean(seg * seg)))
    m = float(peaks.max())
    if m > 0:
        peaks = peaks / m
    return [round(float(x), 4) for x in peaks]


def _hex_color(settings: dict, key: str, default: str = "white") -> str:
    """Validated hex font color; anything that isn't #rrggbb falls back."""
    val = str(settings.get(key) or "")
    return val if re.fullmatch(r"#[0-9a-fA-F]{6}", val) else default


def title_filter(fontfile_escaped: str, fontsize: int, title: str,
                 seam_y: int = 480, box: bool = True, outline: int = 2,
                 color: str = "white") -> str:
    """drawtext for the title: visible 0-1.8s, faded out by 2.2s.

    Sits just above the seam line so it reads as the header of whatever is
    below, in stacked and gameplay-only layouts alike.
    """
    parts = [
        f"drawtext=textfile={_textfile(title)}",
        f":fontfile='{fontfile_escaped}'",
        f":fontsize={int(fontsize)}",
        f":fontcolor={_safe_color(color)}",
        f":borderw={int(outline)}:bordercolor=black",
    ]
    if box:
        parts.append(":box=1:boxcolor=black@0.55:boxborderw=6")
    parts += [
        ":x=(w-text_w)/2",
        f":y={seam_y}-text_h-14",
        ":alpha='if(lt(t,1.8),1,if(lt(t,2.2),(2.2-t)/0.4,0))'",
    ]
    return "".join(parts)


def captions_filters(fontfile_escaped: str, fontsize: int,
                     windows: list[tuple[float, float, str]],
                     seam_y: int = 480,
                     box: bool = True,
                     frame_w: int = 1080,
                     outline: int = 2,
                     color: str = "white") -> list[str]:
    """One drawtext per caption window, just below the seam line.

    box=True keeps the black semi-transparent plate behind the text;
    box=False renders clean outlined text with no background. Multi-line
    captions (pre-wrapped to the frame width) are vertically centered on
    the block's height so the text grows around the seam, not below it.
    """
    out = []
    box_opts = ":box=1:boxcolor=black@0.55:boxborderw=6" if box else ""
    line_h = int(fontsize * 1.25)   # approx render line height
    usable_w = min(1000, frame_w - 80)
    for s, e, text in windows:
        # Re-wrap defensively (windows may come from an older session).
        wrapped = wrap_caption_pixels(str(text), fontsize, usable_w)
        n_lines = wrapped.count("\n") + 1
        block_h = n_lines * line_h
        # Anchor the block's TOP just below the seam so multi-line blocks
        # grow downward into the gameplay area. Centering them on the seam
        # pushed large blocks up into the title's space.
        y = seam_y + 14
        out.append(
            f"drawtext=textfile={_textfile(wrapped)}"
            f":fontfile='{fontfile_escaped}'"
            f":fontsize={int(fontsize)}"
            f":fontcolor={_safe_color(color)}"
            f":borderw={int(outline)}:bordercolor=black"
            f"{box_opts}"
            ":x=(w-text_w)/2"
            f":y={y}"
            f":enable='between(t,{s:.3f},{e:.3f})'"
            f":alpha='if(lt(t,{s + 0.25:.3f}),(t-{s:.3f})/0.25,1)'"
        )
    return out


def build_overlay_chain(fontfile_escaped: str, title: str,
                        captions: list[tuple[float, float, str]],
                        settings: dict, gameplay_only: bool) -> str:
    """Comma-joined drawtext chain for the 9:16 output.

    The seam is always at y=480 in the 1080x1920 frame — the position the
    chat/gameplay border would occupy even when the chat panel is dropped.
    """
    if not title and not captions:
        return ""
    fs_title = int(settings.get("overlay_fontsize_title", 56))
    fs_cap = int(settings.get("overlay_fontsize_caption", 34))
    t_outline = int(settings.get("overlay_outline_title", 2))
    c_outline = int(settings.get("overlay_outline_caption", 2))
    t_color = _hex_color(settings, "overlay_color_title")
    c_color = _hex_color(settings, "overlay_color_caption")
    parts: list[str] = []
    if title:
        parts.append(title_filter(
            fontfile_escaped, fs_title, title,
            box=bool(settings.get("overlay_title_box", True)),
            outline=t_outline, color=t_color))
    if captions:
        parts.extend(captions_filters(
            fontfile_escaped, fs_cap, captions,
            box=bool(settings.get("overlay_caption_box", True)),
            outline=c_outline, color=c_color))
    return ",".join(parts)


def wrap_caption(text: str, max_chars: int = 28) -> str:
    """Greedy word wrap to at most 2 lines; longer text is ellipsized."""
    words = str(text).split()
    if not words:
        return ""
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip()
        if len(cand) <= max_chars or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = w
        if len(lines) == 2:
            break
    if len(lines) == 2:
        # Used both lines; if words remain, the caption overflows.
        remaining = words[len(" ".join(lines).split()):]
        if remaining or len(cur) > max_chars:
            # Rebuild second line, ellipsize.
            second = lines[1]
            if len(cur) <= max_chars:
                second = f"{second} {cur}".strip()
            lines[1] = second[: max_chars - 3].rstrip() + "..."
        elif cur:
            lines[1] = f"{lines[1]} {cur}".strip()[: max_chars]
        return "\n".join(lines)
    if cur:
        lines.append(cur)
    return "\n".join(lines)


# Average glyph advance as a fraction of the font size. A rough but stable
# estimate for proportional sans faces at caption sizes (measured against
# DejaVu/Dortmund renders); wrap only needs to be conservative, not exact.
_AVG_GLYPH_EM = 0.58


def _text_w(text: str, fontsize: int) -> float:
    return len(text) * fontsize * _AVG_GLYPH_EM


def wrap_caption_pixels(text: str, fontsize: int, usable_w: float,
                        max_lines: int = 3) -> str:
    """Word-wrap a caption to fit `usable_w` px at `fontsize`.

    Greedy word wrap measured in estimated pixel width (not characters), so
    the same text wraps to more lines as the font size grows. At most
    `max_lines` (3); overflowing words are ellipsized onto the last line.
    Newlines in the input are preserved as forced breaks.
    """
    if not text:
        return ""
    text = str(text)
    paras: list[str] = []
    for para in text.split("\n"):
        words = para.split()
        if not words:
            continue
        lines: list[str] = []
        cur = ""
        for w in words:
            cand = f"{cur} {w}".strip()
            if _text_w(cand, fontsize) <= usable_w or not cur:
                cur = cand
            else:
                lines.append(cur)
                cur = w
                if len(lines) == max_lines:
                    break
        overflow = len(lines) == max_lines
        if overflow:
            # Squeeze the remaining words (plus `cur`) into the last line,
            # ellipsized to fit.
            tail = " ".join(words[words.index(cur):]) if cur in words else cur
            last = lines[-1]
            budget = int(usable_w / (fontsize * _AVG_GLYPH_EM))
            candidate = f"{last} {tail}".strip()
            if len(candidate) > budget:
                candidate = candidate[: max(1, budget - 3)].rstrip() + "..."
            lines[-1] = candidate
        elif cur:
            lines.append(cur)
        paras.append("\n".join(lines))
    return "\n".join(paras)


def caption_windows_from_transcript(lines: list[dict], chunk_offset: float,
                                    duration: float,
                                    fontsize: int = 34) -> list[tuple[float, float, str]]:
    """Map VOD-absolute transcript lines into chunk-relative caption windows.

    Transcript times are seconds from the start of the VOD; the downloaded
    chunk begins `chunk_offset` seconds in. Lines fully outside the chunk are
    dropped; lines straddling an edge are clamped into [0, duration].
    """
    out: list[tuple[float, float, str]] = []
    for line in lines or []:
        try:
            s = float(line["start"]) - chunk_offset
            e = float(line["end"]) - chunk_offset
        except (KeyError, TypeError, ValueError):
            continue
        text = clean_caption_text(str(line.get("text") or ""))
        if not text:
            continue
        s2 = max(0.0, s)
        e2 = min(duration, e)
        if e2 - s2 < 0.2:          # fully outside (or a sliver)
            continue
        if load_settings().get("caption_word_mode", True) and e2 - s2 > 4.0:
            # Word-timed mode: long lines split into word-group windows with
            # the span distributed across words (approximated by length).
            _split_long_line(s2, e2, text, out)
            continue
        # Wrap to the frame width for the configured font size so nothing
        # runs off-screen; captions_filters centers the block vertically.
        out.append((s2, e2, wrap_caption_pixels(text, fontsize, 1000)))
    return out


def ensure_caption_audio(input_path: str) -> str:
    """16k mono wav for transcription, reused from VAD prep when fresh."""
    wav_path = str(DOWNLOADS / "vad_16k_mono.wav")
    if (os.path.exists(wav_path)
            and os.path.getmtime(wav_path) >= os.path.getmtime(input_path)):
        return wav_path
    res = _run([
        "ffmpeg", "-y", "-i", input_path,
        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-vn", wav_path,
    ])
    if res.returncode != 0 or not os.path.exists(wav_path):
        raise RuntimeError(f"Caption audio prep failed: {_tail(res.stderr)}")
    return wav_path


def _norm_word(w) -> dict | None:
    """faster-whisper word dict (or tuple) → {word, start, end}; None to skip."""
    if isinstance(w, dict):
        text = str(w.get("word") or "").strip()
        s, e = w.get("start"), w.get("end")
    else:
        try:
            text, s, e = str(w[0]).strip(), w[1], w[2]
        except (TypeError, ValueError, IndexError):
            return None
    if not text or s is None or e is None:
        return None
    try:
        return {"word": text, "start": float(s), "end": float(e)}
    except (TypeError, ValueError):
        return None


_PUNCT_END = tuple(".!?…")


def build_word_windows(segments: list[dict], max_words: int = 3,
                       max_gap: float = 0.3) -> list[tuple[float, float, str]]:
    """Group word timestamps into caption windows.

    Breaks on: max_words, gaps > max_gap, or sentence-ending punctuation.
    Returns [(start, end, text)].
    """
    wins: list[tuple[float, float, str]] = []
    cur_words: list[dict] = []

    def flush():
        if not cur_words:
            return
        text = " ".join(w["word"] for w in cur_words)
        wins.append((cur_words[0]["start"], cur_words[-1]["end"], text))
        cur_words.clear()

    for seg in segments:
        for raw in seg.get("words") or []:
            w = _norm_word(raw)
            if w is None:
                continue
            if cur_words:
                gap = w["start"] - cur_words[-1]["end"]
                prev = cur_words[-1]["word"]
                if (gap > max_gap or len(cur_words) >= max_words
                        or prev.endswith(_PUNCT_END)):
                    flush()
            cur_words.append(w)
        flush()  # segments are hard boundaries
    flush()
    return wins


def build_word_windows_from_lines(lines: list[dict]) -> list[tuple[float, float, str]]:
    """Whole-line windows for VOD transcripts (no word timestamps available).

    Time span is distributed across words proportional to len(word)+1 so the
    window timing approximates speech rhythm.
    """
    wins = []
    for line in lines:
        try:
            ls, le = float(line.get("start")), float(line.get("end"))
        except (TypeError, ValueError):
            continue
        text = clean_caption_text(str(line.get("text") or ""))
        if not text or le <= ls:
            continue
        wins.append((max(0.0, ls), le, text))
    return wins


_STOPWORDS = frozenset("""
a about after all also am an and any are as at be because been but by can
come could day did do does doing don down during each even every first for
from get go going got had has have he her here hers him his how i if in
into is it its just like me more most my no not now of oh off on once one
only or other our out over own said same she should so some such than that
the their them then there these they this those through to too up us very
was we well were what when where which while who why will with would yeah
you your y'all guys
""".split())


def suggest_tags(lines: list[dict], limit: int = 6) -> list[str]:
    """Suggested tags from transcript lines: frequent, salient tokens.

    Scores frequency x capitalization; drops stopwords, chat artifacts
    ('>>'), and junk; returns at most `limit` clean tags.
    """
    from collections import Counter
    counts: Counter = Counter()
    cap_counts: Counter = Counter()
    for line in lines or []:
        text = clean_caption_text(str(line.get("text") or ""))
        for raw in text.split():
            tok = raw.strip(".,!?;:\"'()[]{}").replace(">>", "").strip()
            if not tok or len(tok) < 3 or len(tok) > 30:
                continue
            low = tok.lower()
            if low in _STOPWORDS:
                continue
            counts[low] += 1
            if tok[0].isupper():
                cap_counts[low] += 1
    scored = sorted(counts.items(), key=lambda kv: (-kv[1] - cap_counts[kv[0]], -cap_counts[kv[0]], kv[0]))
    out = []
    for tok, _ in scored:
        # prefer the capitalized form when it appeared capitalized
        display = tok.capitalize() if cap_counts.get(tok) else tok
        if display not in out:
            out.append(display)
        if len(out) >= limit:
            break
    return out


def _split_long_line(s: float, e: float, text: str,
                     out: list[tuple[float, float, str]]) -> None:
    """Distribute a long line's span across word-group windows (≤3 words)."""
    words = text.split()
    if len(words) < 2:
        out.append((s, e, text))
        return
    # group into chunks of <=3 words
    chunks = [words[i:i + 3] for i in range(0, len(words), 3)]
    weights = [sum(len(w) + 1 for w in ch) for ch in chunks]
    total = sum(weights)
    t = s
    for ch, w in zip(chunks, weights):
        t2 = e if ch is chunks[-1] else t + (e - s) * (w / total)
        out.append((t, t2, " ".join(ch)))
        t = t2


def smooth_windows(windows: list[tuple[float, float, str]],
                   min_dur: float = 0.7,
                   max_dur: float = 4.0) -> list[tuple[float, float, str]]:
    """Enforce display-duration floors/ceilings.

    Too-short windows: extend toward the next window's start when there is
    room; when wedged against the next window (no room), merge forward into
    it. Too-long windows split at word boundaries.
    """
    # Phase 1: floor (extend or merge forward)
    floored: list[list] = []
    for s, e, text in windows:
        if floored and (s - floored[-1][1]) < 1e-9 and (e - s) < min_dur \
                and (floored[-1][1] - floored[-1][0]) < min_dur:
            # both this and previous are sub-min and contiguous -> merge
            floored[-1][1] = e
            floored[-1][2] = floored[-1][2] + " " + text
            continue
        floored.append([s, e, text])
    for i, item in enumerate(floored):
        s, e, text = item
        if e - s >= min_dur:
            continue
        nxt = floored[i + 1][0] if i + 1 < len(floored) else None
        if nxt is not None and nxt > s:
            item[1] = max(e, min(s + min_dur, nxt))
        elif nxt is None:
            item[1] = s + min_dur
    # Phase 2: ceiling (split)
    out = []
    for s, e, text in floored:
        if e - s > max_dur:
            words = text.split()
            if len(words) >= 2:
                k = max(2, int((e - s) / max_dur) + 1)
                per = max(1, len(words) // k)
                chunks = [words[j:j + per] for j in range(0, len(words), per)]
                span = (e - s) / len(chunks)
                for j, ch in enumerate(chunks):
                    out.append((s + j * span, s + (j + 1) * span, " ".join(ch)))
                continue
        out.append((s, e, text))
    return out


def windows_from_segments(segments: list[dict], word_mode: bool = True,
                          max_words: int = 3) -> list[tuple[float, float, str]]:
    """Caption windows from whisper segments: word-grouped or whole-line."""
    if word_mode:
        return smooth_windows(build_word_windows(segments, max_words=max_words))
    wins = []
    for seg in segments:
        text = clean_caption_text(str(seg.get("text") or "")).replace("\n", " ").strip()
        if not text:
            # fall back to the segment's own words (test fakes may omit text)
            words = [w.get("word", "") for w in
                     (_norm_word(w) or {} for w in (seg.get("words") or []))
                     if w]
            text = " ".join(words).strip()
        try:
            s, e = float(seg.get("start")), float(seg.get("end"))
        except (TypeError, ValueError):
            continue
        if text and e > s:
            wins.append((s, e, text))
    return smooth_windows(wins)


def transcribe_to_windows(wav_path: str, duration: float,
                          progress: Callable[..., None] | None = None) -> list[tuple[float, float, str]]:
    """Local speech-to-text -> caption windows via faster-whisper.

    The `small` model (~475MB) is downloaded once into models/faster-whisper-
    small and reused. int8 on CPU is the right trade for a machine whose GPU
    belongs to Ollama and x264.
    """
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise RuntimeError(
            "faster-whisper is not installed. Run `uv sync` to add it."
        ) from e
    model_dir = str(MODELS / "faster-whisper-small")
    model = WhisperModel(
        "small", device="cpu", compute_type="int8",
        download_root=model_dir,
    )
    if progress:
        progress(0.15, desc="Transcribing audio…")
    segments_iter, _info = model.transcribe(wav_path, vad_filter=True,
                                            word_timestamps=True)
    # Collect raw segments (with word dicts) first so the word-mode branch
    # can group across the whole transcript.
    raw_segments: list[dict] = []
    for seg in segments_iter:
        try:
            raw_segments.append({
                "start": float(seg.start),
                "end": float(seg.end),
                "text": seg.text or "",
                "words": list(getattr(seg, "words", None) or []),
            })
        except (TypeError, ValueError):
            continue
    word_mode = bool(load_settings().get("caption_word_mode", True))
    windows = [
        (max(0.0, s), min(duration, e), t)
        for s, e, t in windows_from_segments(raw_segments, word_mode=word_mode)
        if e > s
    ]
    windows = [(s, e, t) for s, e, t in windows if t and e - s >= 0.2]
    if progress:
        progress(0.5, desc="Transcription done")
    return windows


def probe_video_dims(path: str) -> tuple[int, int]:
    """(width, height) of the first video stream via ffprobe. (0,0) on failure."""
    res = _run([
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height",
        "-of", "csv=p=0:s=x",
        path,
    ])
    try:
        w, h = res.stdout.strip().split("x")
        return int(w), int(h)
    except Exception:
        return 0, 0


def export_videos(input_path: str, settings: dict, segments=None,
                  progress: Callable[..., None] | None = None,
                  quality: str = "standard") -> tuple[str, str]:
    """Render both outputs.

    quality: 'draft' (CRF 28/veryfast, 720p-class sizes — quick review
    renders) or 'standard' (CRF 18/fast, full quality). Unknown names fall
    back to standard.
    """
    cfg = {**DEFAULT_SETTINGS, **settings}
    preset = QUALITY_PRESETS.get(quality, QUALITY_PRESETS["standard"])
    want_gpu = bool(cfg.get("use_gpu", False)) and gpu_encode_available()
    enc = quality_encode_args(quality, use_gpu=want_gpu)
    horiz_out = str(EXPORTS / "horizontal_16_9.mp4")
    vert_out = str(EXPORTS / "vertical_9_16.mp4")
    zoom = max(1.0, float(cfg.get("gameplay_zoom", 1.25)))
    chat_crop = cfg.get("chat_crop", "420:480:0:600")

    # Clamp chat_crop to the actual input frame so a stale or hand-edited
    # settings.json can't push ffmpeg into an out-of-bounds crop error, and
    # build an absolute gameplay crop centered on the gameplay region.
    gameplay_crop = None
    vw, vh = probe_video_dims(input_path)
    if vw > 0 and vh > 0:
        chat_crop, _ = clamp_crop_to_frame(chat_crop, vw, vh)
        gameplay_crop = resolve_gameplay_crop(vw, vh, cfg)

    # --- 16:9 ---
    extra_inputs: list[str] = []
    intro = None
    outro = None
    if cfg.get("outro_enabled"):
        op = str(cfg.get("outro_path") or "").strip()
        if op and os.path.exists(op):
            if cfg.get("extra_16x9"):
                intro = op
                extra_inputs.append(op)
            if not cfg.get("outro_916_disabled"):
                outro = op
                if not (intro and intro == op):
                    extra_inputs.append(op)
    fc_169 = _filter_16_9(
        segments, loudnorm=bool(cfg.get("loudnorm_enabled", True)),
        intro=intro, xfade=float(cfg.get("outro_xfade", 0.5)))
    if fc_169 is None:
        cmd_169 = ["ffmpeg", "-y", "-i", input_path,
                   "-c", "copy", "-movflags", "+faststart", horiz_out]
    else:
        hargs = [*enc]
        if preset["horiz_w"] != 1920:
            # draft downscale must live inside the graph (a simple -vf cannot
            # follow -filter_complex). Patch it in after the graph is built.
            cmd_169_draft_scale = f"scale={preset['horiz_w']}:-2"
        else:
            cmd_169_draft_scale = None
        cmd_169 = ["ffmpeg", "-y", "-i", input_path,
                   *[p for x in extra_inputs for p in ("-i", x)],
                   "-filter_complex", fc_169,
                   "-map", "[vout]", "-map", "[aout]",
                   *hargs,
                   "-c:a", "aac", "-movflags", "+faststart", horiz_out]
        if cmd_169_draft_scale:
            fc = cmd_169[cmd_169.index("-filter_complex") + 1]
            cmd_169[cmd_169.index("-filter_complex") + 1] = (
                fc + f";[vout]scale={preset['horiz_w']}:-2[vout169]")
            hmap = cmd_169.index("[vout]")
            cmd_169[hmap] = "[vout169]"

    # --- 9:16 ---
    content_dur = 0.0
    if segments:
        content_dur = sum(e - s for s, e in segments)
    else:
        content_dur = _probe_duration(input_path)
    outro_916 = outro
    fc_916 = _filter_9_16(
        segments, chat_crop, gameplay_crop, zoom,
        gameplay_only=bool(cfg.get("gameplay_only", False)),
        loudnorm=bool(cfg.get("loudnorm_enabled", True)),
        outro=outro_916,
        xfade=float(cfg.get("outro_xfade", 0.5)),
        content_dur=content_dur,
        input_path=input_path,
    )
    outro_input_916 = [p for x in ([outro_916] if outro_916 else []) for p in ("-i", x)]
    if segments:
        audio_map = ["-map", "[a]"]
    elif outro_916 and _probe_has_audio(outro_916):
        # no-segments outro graph now carries its own [a] (content+outro fade)
        audio_map = ["-map", "[a]"]
    else:
        # No-segments filter only emits [v]; pass audio through untouched.
        audio_map = ["-map", "0:a?"]
    cmd_916 = ["ffmpeg", "-y", "-i", input_path, *outro_input_916,
               "-filter_complex", fc_916,
               "-map", "[v]", *audio_map,
               *enc,
               "-c:a", "aac", "-movflags", "+faststart", vert_out]
    # draft mode renders the vertical at reduced height. Must live inside the
    # complex graph: a simple -vf cannot follow -filter_complex on one stream.
    # Patch the command's own filter_complex (cmd_916 already embeds fc_916).
    if preset["vert_h"] != 1920:
        fc = cmd_916[cmd_916.index("-filter_complex") + 1]
        cmd_916[cmd_916.index("-filter_complex") + 1] = (
            fc + f";[v]scale=-2:{preset['vert_h']}[vout916]")
        vmap = cmd_916.index("[v]")
        cmd_916[vmap] = "[vout916]"

    # Both encodes read the same input file and write separate outputs, so
    # they run concurrently — on an 8-core box the two x264 encodes overlap
    # and wall-clock render time drops roughly 30-40%. Each reports real
    # progress via `-progress`; combined, each encode owns half the bar.
    if progress:
        progress(0.0, desc="Rendering 16:9 and 9:16 in parallel…")
    dur169 = _probe_duration(input_path)
    if intro:
        dur169 += _outro_duration(intro) - float(cfg.get("outro_xfade", 0.5))
    dur916 = content_dur
    if outro_916:
        dur916 += _outro_duration(outro_916) - float(cfg.get("outro_xfade", 0.5))
    state = {"a": 0.0, "b": 0.0, "last": -1.0}

    def _emit_combined():
        if not progress:
            return
        total = (state["a"] + state["b"]) / 2.0
        if total > state["last"] + 0.005 or (total == 0 and state["last"] < 0):
            state["last"] = total
            try:
                progress(min(0.99, total), desc="Rendering…")
            except Exception:
                pass

    def _run_169():
        return _encode_with_progress(cmd_169, dur169,
                                     lambda f: (_set_a(f), _emit_combined()))

    def _set_a(f):
        state["a"] = f

    def _set_b(f):
        state["b"] = f

    def _run_916():
        return _encode_with_progress(cmd_916, dur916,
                                     lambda f: (_set_b(f), _emit_combined()))

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_169 = pool.submit(_run_169)
        fut_916 = pool.submit(_run_916)
        res_169 = fut_169.result()
        res_916 = fut_916.result()
    if res_169.returncode != 0:
        raise RuntimeError(f"FFmpeg 16:9 failed: {_tail(res_169.stderr)}")
    if res_916.returncode != 0:
        raise RuntimeError(f"FFmpeg 9:16 failed: {_tail(res_916.stderr)}")
    if progress:
        progress(1.0, desc="Render complete")
    return horiz_out, vert_out


def _parse_ffmpeg_progress(lines, total_us: float) -> list[float]:
    """Extract fractions (0..1) from `-progress pipe:1` line streams."""
    vals: list[float] = []
    if total_us <= 0:
        return vals
    for line in lines:
        line = line.strip()
        if line.startswith("out_time_us="):
            try:
                us = int(line.split("=", 1)[1])
            except ValueError:
                continue
            frac = max(0.0, min(1.0, us / total_us))
            if vals and frac <= vals[-1]:
                continue
            vals.append(frac)
    return vals


def _encode_with_progress(cmd: list[str], total_dur_s: float,
                          on_frac) -> object:
    """Run one encode, streaming -progress output to on_frac(0..1).

    Returns the CompletedProcess-compatible result of `_run`. The encode is
    launched with `-progress pipe:2`... actually pipe:1 is consumed here via
    Popen with stdout=PIPE; stderr is captured to a temp buffer for errors.
    """
    import subprocess as _sp
    cmd = list(cmd)
    # insert -progress before the output path
    idx = cmd.index("-progress") if "-progress" in cmd else len(cmd) - 1
    if "-progress" not in cmd:
        cmd.insert(len(cmd) - 1, "-progress")
        cmd.insert(len(cmd) - 1, "pipe:1")
    total_us = max(0.0, total_dur_s) * 1_000_000
    proc = _sp.Popen(cmd, stdout=_sp.PIPE, stderr=_sp.PIPE, text=True,
                     errors="replace")
    # ffmpeg writes its banner/warnings to stderr continuously; with
    # stderr=PIPE and nobody draining it, the 64KB buffer fills and ffmpeg
    # blocks mid-encode. Drain it on a thread; keep only the tail for errors.
    import threading as _th
    err_chunks: list[str] = []

    def _drain():
        try:
            for chunk in iter(lambda: proc.stderr.read(4096) if proc.stderr else "", ""):
                if not chunk:
                    break
                err_chunks.append(chunk)
                if sum(len(c) for c in err_chunks) > 20_000:
                    del err_chunks[0]
        except Exception:
            pass

    drainer = _th.Thread(target=_drain, daemon=True)
    drainer.start()
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            line = line.strip()
            if line.startswith("out_time_us=") and total_us > 0:
                try:
                    us = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                frac = max(0.0, min(1.0, us / total_us))
                try:
                    on_frac(frac)
                except Exception:
                    pass
        proc.wait()
        drainer.join(timeout=2.0)
        err_tail = "".join(err_chunks)[-800:]
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
        try:
            proc.stderr.close()
        except Exception:
            pass

    class _Res:
        returncode = proc.returncode
        stderr = err_tail
        stdout = ""

    return _Res()



def detect_left_panel_right(frame_path: str) -> int:
    """Right edge (px) of a solid-colored side panel on the left, or 0 if none.

    Streams that keep chat in a fixed left column usually paint that column a
    roughly uniform color, so the column-mean color jumps sharply at the panel
    boundary. Scan left -> right and return the first sustained jump.
    """
    try:
        with Image.open(frame_path).convert("RGB") as img:
            a = np.asarray(img, dtype=np.float32)
        h, w, _ = a.shape
        if w < 40:
            return 0
        # A real chat panel is uniform down its whole height. Dark scenes can
        # imitate a smooth left->right gradient; measure row spread too and
        # bail when the left strip is not actually uniform vertically. Panels
        # are near-flat (col_spread < 4); game footage is rarely this smooth.
        left = a[:, : int(w * 0.10)]
        row_spread = float(left.std(axis=1).mean())   # variance within each row
        col_spread = float(left.std(axis=0).mean())   # variance down each column
        if col_spread > 4.0 or col_spread > row_spread:
            return 0
        col_mean = a.mean(axis=0)                      # (w, 3)
        ref = np.median(col_mean[: max(4, w // 33)], axis=0)
        dist = np.linalg.norm(col_mean - ref, axis=1)
        k = 9
        smooth = np.convolve(dist, np.ones(k) / k, mode="same")
        lo, hi = int(w * 0.03), int(w * 0.60)
        base = float(np.percentile(smooth[: max(10, w // 33)], 90))
        thr = max(40.0, base + 30.0)
        run = 0
        for i in range(lo, hi):
            if smooth[i] > thr:
                run += 1
                if run >= 12:
                    boundary = i - 11
                    return boundary if boundary >= int(w * 0.08) else 0
            else:
                run = 0
        return 0
    except Exception:
        return 0


def _corner_chat_box(frame_path: str) -> tuple[int, int, int, int] | None:
    """Bottom-anchored box (x0, y0, x1, y1) around corner chat, or None.

    Corner-chat overlays draw bright text on a dark translucent box over the
    video. Edge energy (not brightness) separates text from smooth glows, and
    anchoring at the bottom-left corner keeps game HUD elsewhere in the frame
    from being mistaken for chat. The box is normalized to the 1080x480 export
    panel aspect so the scaler never center-crops text away, with a minimum
    width of 30% of the frame so short chats don't get blown up hugely.
    """
    try:
        with Image.open(frame_path).convert("RGB") as img:
            a = np.asarray(img, dtype=np.float32)
    except Exception:
        return None
    h, w, _ = a.shape
    if h < 120 or w < 120:
        return None
    y_top = int(h * 0.55)
    region = a[y_top:, : int(w * 0.45)]
    gray = region.mean(axis=2)
    gy, gx = np.gradient(gray)
    text = np.sqrt(gx * gx + gy * gy) > 25.0
    if text.mean() < 0.004:      # nothing chat-like in the corner
        return None
    row_counts = text.sum(axis=1)
    min_row = max(3, int(w * 0.006))
    line_gap = max(8, int(h * 0.02))       # rows allowed between chat lines
    last = len(row_counts) - 1 - int(np.argmax(row_counts[::-1] >= min_row))
    band_top = last
    gap = 0
    for i in range(last - 1, -1, -1):
        if row_counts[i] >= min_row:
            band_top = i
            gap = 0
        else:
            gap += 1
            if gap > line_gap:
                break
    band = text[band_top: last + 1]
    col_counts = band.sum(axis=0)
    min_col = max(2, int(len(band) * 0.05))
    col_gap = max(12, int(w * 0.012))
    x1 = 0
    gap = 0
    for i in range(len(col_counts)):
        if col_counts[i] >= min_col:
            x1 = i
            gap = 0
        else:
            gap += 1
            if gap > col_gap:
                break
    # Ignore a sliver; that's a watermark, not chat.
    if (last - band_top) < h * 0.04 or x1 < w * 0.08:
        return None

    # Normalize: bottom-anchored, left-anchored, 1080x480 panel aspect.
    pad = 10
    bx0 = 0
    bx1 = min(int(w * 0.45), x1 + pad)
    bx1 = max(bx1, int(w * 0.30))          # don't over-zoom tiny chats
    by1 = h
    band_top_adj = y_top + band_top - pad
    max_band_h = int(bx1 * 480 / 1080) // 2 * 2
    need_h = (bx1 - bx0) * 480 // 1080
    if h - band_top_adj > max_band_h:
        # More chat lines than fit at max width: keep the newest (bottom)
        # lines; scale=increase would otherwise crop text left+right.
        by0 = h - max_band_h
    else:
        by0 = min(band_top_adj, h - need_h)
    return bx0, max(0, by0), bx1, by1


def _vote_corner_box(paths: list[str]) -> tuple[int, int, int, int] | None:
    """Widest corner-chat box across candidate frames, or None when all fail.

    A single frame can catch the chat box mid-fade or behind a menu. Voting
    over the top-3 frames and taking the widest detected box is the most
    conservative choice: it never clips text that another frame saw.
    """
    boxes = [b for b in (_corner_chat_box(p) for p in paths) if b]
    if not boxes:
        return None
    return max(boxes, key=lambda b: b[2] - b[0])


def auto_detect_layout_from_frame(frame_path: str, current_settings: dict) -> tuple[dict, str]:
    """Detect a solid chat/side panel and center the gameplay on what's left.

    Frame analysis rather than the vision LLM: the bundled qwen3-vl model spends
    its whole token budget "thinking" and never returns stable pixel
    coordinates, while the panel edge is a clean, deterministic signal.
    """
    with Image.open(frame_path) as img:
        frame_w, frame_h = img.size
    updated = {**current_settings}
    # Vote across every saved candidate frame (extract_preview_frame writes
    # the top-3 to downloads/preview_frames/); the primary preview frame is
    # always included so the function also works standalone.
    candidates = [frame_path]
    frames_dir = DOWNLOADS / "preview_frames"
    if frames_dir.is_dir():
        for p in sorted(frames_dir.glob("*.png")):
            sp = str(p)
            if sp not in candidates:
                candidates.append(sp)
    boundary = detect_left_panel_right(frame_path)
    corner = None if boundary > 0 else _vote_corner_box(candidates)
    if boundary > 0:
        # Keep the configured chat height / vertical position, but span the
        # full panel width so the ends of chat lines are not clipped.
        _, (_, ch, _, cy) = clamp_crop_to_frame(
            current_settings.get("chat_crop", "420:480:0:600"), frame_w, frame_h)
        chat_w = max(64, min(boundary - 2, frame_w))
        chat_w -= chat_w % 2
        updated["chat_crop"] = f"{chat_w}:{ch}:0:{cy}"
        updated["gameplay_x0"] = round(boundary / frame_w, 4)
        notes = (f"Detected {boundary}px side panel: chat widened to {chat_w}px, "
                 f"gameplay centered on the right region.")
    elif corner is not None:
        # Corner-chat overlay: crop exactly the measured box (with a small
        # margin) so text is neither cut off nor blown up past legibility.
        x0, y0, x1, y1 = corner
        cw = max(64, x1 - x0)
        chh = max(64, y1 - y0)
        cw -= cw % 2
        chh -= chh % 2
        updated["chat_crop"] = f"{cw}:{chh}:{x0 - x0 % 2}:{y0 - y0 % 2}"
        updated["gameplay_x0"] = 0.0
        notes = (f"Detected corner chat overlay: chat crop set to {cw}x{chh} "
                 f"at ({x0},{y0}); gameplay centered on the full frame.")
    else:
        updated["gameplay_x0"] = 0.0
        notes = "No solid left side panel detected; gameplay centered on the full frame."
    # A fresh clip always starts from the auto guess; any hand-dragged gameplay
    # crop from the previous clip should not leak into this one.
    updated["gameplay_crop"] = ""
    updated["manual_segments"] = None
    updated["gameplay_zoom"] = round(max(1.0, min(2.0, float(updated.get("gameplay_zoom", 1.25)))), 2)
    return updated, notes


def draw_crop_preview(frame_path: str, settings: dict, out_png: str | None = None) -> str:
    if out_png is None:
        out_png = str(DOWNLOADS / "crop_preview.png")
    with Image.open(frame_path).convert("RGB") as img:
        w, h = img.size
        _, (cw, ch, cx, cy) = clamp_crop_to_frame(settings.get("chat_crop", "420:480:0:600"), w, h)
        gameplay_crop = resolve_gameplay_crop(w, h, settings)
        gw, gh, gx0, gy0 = _parse_crop_numbers(gameplay_crop) or gameplay_crop_box(
            w, h, settings.get("gameplay_zoom", 1.25), settings.get("gameplay_x0", 0.0))
        gx1, gy1 = gx0 + gw, gy0 + gh
        draw = ImageDraw.Draw(img)
        draw.rectangle([gx0, gy0, gx1, gy1], outline=(0, 230, 118), width=4)
        draw.text((gx0 + 8, max(4, gy0 + 8)), "GAMEPLAY CROP -> BOTTOM", fill=(0, 230, 118))
        draw.rectangle([cx, cy, cx + cw, cy + ch], outline=(255, 214, 0), width=4)
        draw.text((cx + 8, max(4, cy - 18)), f"CHAT CROP ({cw}x{ch}) -> TOP", fill=(255, 214, 0))
        img.save(out_png)
    return out_png


def _splice_overlay(fc: str, chain: str) -> str:
    """Route the 9:16 filter's final video label through an overlay chain.

    Branches on the shape actually present instead of blind string surgery:
    the no-segments shapes end "setsar=1[v]", the segments shapes end their
    video concat with "a=0[v];". In both cases [v] becomes [vbase], the
    overlay chain runs, and [v] is re-emitted as the terminal label.
    """
def _splice_overlay(fc: str, chain: str, video_label: str = "[v]") -> str:
    """Route the filter's final video label through an overlay chain.

    Branches on the shape actually present instead of blind string surgery:
    the no-segments shapes end "setsar=1[v]", the segments shapes end their
    video concat with "a=0[v];". In both cases [v] becomes [vbase], the
    overlay chain runs, and [v] is re-emitted as the terminal label.
    Pass video_label to splice a differently-named terminal (16:9 graphs
    end in [vout]).
    """
    vl = video_label
    if f"setsar=1{vl}" in fc:
        return fc.replace(
            f"setsar=1{vl}", f"setsar=1[vbase];[vbase]{chain},setsar=1{vl}")
    if f"a=0{vl};" in fc:
        return fc.replace(
            f"a=0{vl};", f"a=0[vbase];[vbase]{chain},setsar=1{vl};")
    return f"{fc};{vl}{chain},setsar=1{vl}"


def remap_windows_to_output(windows, segments):
    """Map chunk-time caption windows onto the trimmed output timeline.

    The output is the concatenation of the kept segments, so a window at
    chunk time t shows at (t - segment.start + cumulative_kept_before).
    Windows are intersected with each kept segment: pieces inside kept ranges
    are shifted; pieces inside removed ranges are dropped. windows/segments
    are (start, end[, text]) tuples with disjoint, sorted segments.
    """
    if not windows:
        return []
    if not segments:
        return [(s, e, t) for s, e, t in windows]
    out: list[tuple[float, float, str]] = []
    kept_before = 0.0
    for seg_s, seg_e in segments:
        seg_len = seg_e - seg_s
        for win in windows:
            s, e, text = win[0], win[1], win[2]
            s2, e2 = max(s, seg_s), min(e, seg_e)
            if e2 - s2 >= 0.2:
                out.append((s2 - seg_s + kept_before,
                            e2 - seg_s + kept_before, text))
        kept_before += seg_len
    out.sort()
    return out


def render_captioned_vertical(input_path: str, settings: dict, segments,
                              captions: list[tuple[float, float, str]] | None,
                              title: str, variant: str = "9:16") -> str:
    """Re-encode with title/captions burned in.

    variant "9:16" (default): the vertical output path, same filter as
    export_videos (respecting gameplay_only), outro stitched when enabled.
    variant "16:9": landscape captioned render (horizontal_16_9_captioned.mp4)
    with the outro asset leading as an intro when enabled. The uncaptioned
    exports stay untouched - they remain the clean masters.
    """
    cfg = {**DEFAULT_SETTINGS, **settings}
    if variant == "16:9":
        vert_out = str(EXPORTS / "horizontal_16_9_captioned.mp4")
    else:
        vert_out = str(EXPORTS / "vertical_9_16_captioned.mp4")
    zoom = max(1.0, float(cfg.get("gameplay_zoom", 1.25)))
    chat_crop = cfg.get("chat_crop", "420:480:0:600")
    gameplay_only = bool(cfg.get("gameplay_only", False))

    gameplay_crop = None
    vw, vh = probe_video_dims(input_path)
    if vw > 0 and vh > 0:
        chat_crop, _ = clamp_crop_to_frame(chat_crop, vw, vh)
        gameplay_crop = resolve_gameplay_crop(vw, vh, cfg)

    # Captions are timed on the chunk timeline; the output concatenates the
    # kept segments, so windows must be intersected with and shifted by them.
    captions = remap_windows_to_output(captions or [], segments)

    xfade = float(cfg.get("outro_xfade", 0.5))
    content_dur = (sum(e - s for s, e in segments) if segments
                   else _probe_duration(input_path))
    chain = build_overlay_chain(
        escape_fontfile(resolve_font(str(cfg.get("overlay_font") or ""))),
        title, captions or [], cfg, gameplay_only,
    )
    if variant == "16:9":
        intro = None
        if cfg.get("outro_enabled") and cfg.get("extra_16x9"):
            op = str(cfg.get("outro_path") or "").strip()
            if op and os.path.exists(op):
                intro = op
        fc = _filter_16_9(
            segments, loudnorm=bool(cfg.get("loudnorm_enabled", True)),
            intro=intro, xfade=xfade) or _filter_16_9(segments)
        if fc is None:
            # no segments: simplest valid landscape graph with optional intro
            if intro:
                off = max(0.0, _outro_duration(intro) - xfade)
                fc = (
                    _outro_video_branch(1, 1920, 1080, "io")
                    + "[0:v]fps=30,settb=AVTB[vmain];"
                    + f"[io][vmain]xfade=transition=fade:duration={xfade}:offset={off:.3f}[vout];"
                    + "[0:a]aformat=sample_rates=48000:channel_layouts=stereo[amain];"
                    + "[1:a]aformat=sample_rates=48000:channel_layouts=stereo[ia];"
                    + f"[ia][amain]acrossfade=d={xfade}:c1=tri:c2=tri[aout]"
                )
            else:
                fc = "[0:v]null[vout];[0:a]anull[aout]"
        # map labels for the 16:9 graph are [vout]/[aout]
        vlabel, alabel = "[vout]", "[aout]"
        extra_inputs = [intro] if intro else []
    else:
        outro = None
        if cfg.get("outro_enabled") and not cfg.get("extra_16x9"):
            op = str(cfg.get("outro_path") or "").strip()
            if op and os.path.exists(op):
                outro = op
        fc = _filter_9_16(
            segments, chat_crop, gameplay_crop, zoom,
            gameplay_only=gameplay_only,
            loudnorm=bool(cfg.get("loudnorm_enabled", True)),
            outro=outro, xfade=xfade, content_dur=content_dur,
            input_path=input_path,
        )
        vlabel, alabel = "[v]", "[a]"
        extra_inputs = [outro] if outro else []
    if chain:
        # Route the final video label through the drawtext chain.
        fc = _splice_overlay(fc, chain, video_label=vlabel)

    if segments or (extra_inputs and _probe_has_audio(extra_inputs[0])):
        audio_map = ["-map", alabel]
    elif variant == "16:9":
        audio_map = ["-map", alabel]
    else:
        # No-segments filter only emits [v]; pass audio through untouched.
        audio_map = ["-map", "0:a?"]
    cmd = ["ffmpeg", "-y", "-i", input_path,
           *[p for x in extra_inputs for p in ("-i", x)],
           "-filter_complex", fc,
           "-map", vlabel, *audio_map,
           "-c:v", "libx264", "-crf", "18", "-preset", "fast",
           "-c:a", "aac", "-movflags", "+faststart", vert_out]
    res = _run(cmd)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg captioned render failed: {_tail(res.stderr)}")
    return vert_out


def check_vertical_chat_clip(vertical_path: str, chat_src_crop: str,
                             frame_w: int, frame_h: int) -> str | None:
    """Post-render sanity check: does bright text touch the panel edges?

    The stacked vertical's chat panel is the top 480 rows of the 1080x1920
    output, built with cover+center-crop. Text clipped by the source crop box
    lands hard against the panel's own top/bottom edge, so the check looks at
    rows 0-5 and 474-479 of the output. Warn-only; skipped entirely in
    gameplay-only mode (there is no chat panel) and when the source frame
    height is unknown (frame_h == 0).
    """
    if not vertical_path or not os.path.exists(vertical_path):
        return None
    settings = {**DEFAULT_SETTINGS, **load_settings()}
    if not settings.get("chat_check_enabled", True):
        return None
    if settings.get("gameplay_only", False):
        return None
    if not frame_h or frame_h <= 0:
        return None
    try:
        dims = probe_video_dims(vertical_path)
        if dims != (1080, 1920):
            return None
        duration = probe_duration(vertical_path)
        if duration <= 1.0:
            return None
        with tempfile.TemporaryDirectory(prefix="chat_check_") as tmp:
            for i, t in enumerate(("0.5", f"{duration / 2:.3f}")):
                p = os.path.join(tmp, f"{i}.png")
                res = _run(["ffmpeg", "-y", "-loglevel", "error", "-ss", t,
                            "-i", vertical_path, "-frames:v", "1", p])
                if res.returncode != 0 or not os.path.exists(p):
                    continue
                with Image.open(p).convert("L") as img:
                    a = np.asarray(img, dtype=np.uint8)
                band = a[:480]
                edge = np.concatenate([band[:6].ravel(), band[-6:].ravel()])
                if float((edge > 200).mean()) > 0.02:
                    return ("Chat may be clipped at the edge of the vertical's "
                            "top panel — adjust the chat crop and Re-Render.")
        return None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Plain-English command parsing
# ---------------------------------------------------------------------------
def parse_llm_command(user_prompt: str, current_settings: dict,
                      preview_frame_path: str | None = None) -> tuple[dict, str]:
    system_prompt = (
        "You are an AI video editing assistant for a faceless stream clip pipeline. "
        "Current settings JSON: " + json.dumps(current_settings) + ". "
        "Respond strictly with a JSON object containing only these keys:\n"
        "- 'silence_mode': 'speech' (Silero VAD) or 'db' (ffmpeg dB level trim)\n"
        "- 'threshold': dB string like '-15dB' (db mode only)\n"
        "- 'silence_margin': '0.6s' or '0.2s,0.6s'\n"
        "- 'vad_threshold': float 0.1-0.9 (speech mode only)\n"
        "- 'vad_min_silence_ms': int 50-2000 (speech mode only; min silence to split segments)\n"
"- 'vad_engine': 'silero' | 'ina' (speech detector; ina = inaSpeechSegmenter CNN)\n"
"- 'use_gpu': bool; NVENC (h264_nvenc) encoding when available, x264 fallback otherwise\n"
"- 'silence_sensitivity': int 0-100; drives the VAD threshold when vad_threshold is null (lower = keep more speech)\n"
"- 'silence_head_pad'/'silence_tail_pad': float seconds; asymmetric padding around speech\n"
"- 'silence_merge_gap': float seconds; keep-windows closer than this merge into one\n"
        "- 'db_min_silence_s': float 0.1-5.0 (db mode only; min silence seconds to cut)\n"
        "- 'chat_crop': 'w:h:x:y' (top-left is 0,0)\n"
        "- 'gameplay_crop': 'w:h:x:y' explicit gameplay crop; use '' to auto-center "
        "from gameplay_zoom + gameplay_x0\n"
        "- 'gameplay_zoom': float 1.0-2.0\n"
        "- 'gameplay_x0': float 0.0-0.5, left edge of the gameplay area as a fraction of width "
        "(0 = game fills the full frame; ~0.24 = solid chat panel on the left quarter, game on the right)\n"
        "- 'reply': short explanation of what changed."
    )
    # Always parse commands with the text model. The bundled vision model burns
    # its budget on internal reasoning and never returns clean JSON.
    model = TEXT_MODEL
    content: Any = user_prompt
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system_prompt},
                      {"role": "user", "content": content}],
            temperature=0.1,
        )
        raw = resp.choices[0].message.content or ""
        parsed = _json_extract(raw)
        if not parsed:
            raise RuntimeError(f"no JSON in response: {raw[:200]}")
        updated = {**current_settings}
        if parsed.get("silence_mode") in ("speech", "db"):
            updated["silence_mode"] = parsed["silence_mode"]
        if isinstance(parsed.get("threshold"), str) and parsed["threshold"].strip():
            updated["threshold"] = parsed["threshold"].strip()
        if isinstance(parsed.get("silence_margin"), str) and parsed["silence_margin"].strip():
            updated["silence_margin"] = parsed["silence_margin"].strip()
        if "vad_threshold" in parsed:
            try:
                updated["vad_threshold"] = round(max(0.1, min(0.9, float(parsed["vad_threshold"]))), 2)
            except (TypeError, ValueError):
                pass
        if "vad_min_silence_ms" in parsed:
            try:
                updated["vad_min_silence_ms"] = int(max(50, min(2000, int(parsed["vad_min_silence_ms"]))))
            except (TypeError, ValueError):
                pass
        if "db_min_silence_s" in parsed:
            try:
                updated["db_min_silence_s"] = round(max(0.1, min(5.0, float(parsed["db_min_silence_s"]))), 2)
            except (TypeError, ValueError):
                pass
        if isinstance(parsed.get("chat_crop"), str) and parsed["chat_crop"].strip():
            updated["chat_crop"] = parsed["chat_crop"].strip()
        explicit_gameplay = parsed.get("gameplay_crop")
        if isinstance(explicit_gameplay, str) and explicit_gameplay.strip():
            if _parse_crop_numbers(explicit_gameplay):
                updated["gameplay_crop"] = explicit_gameplay.strip()
        elif "gameplay_zoom" in parsed or "gameplay_x0" in parsed:
            # Moving the auto controls takes the gameplay crop back out of
            # manual mode so the new zoom/region actually applies.
            updated["gameplay_crop"] = ""
        if "gameplay_zoom" in parsed:
            try:
                updated["gameplay_zoom"] = round(max(1.0, min(2.0, float(parsed["gameplay_zoom"]))), 2)
            except (TypeError, ValueError):
                pass
        if "gameplay_x0" in parsed:
            try:
                updated["gameplay_x0"] = round(max(0.0, min(0.5, float(parsed["gameplay_x0"]))), 4)
            except (TypeError, ValueError):
                pass
        if preview_frame_path and os.path.exists(preview_frame_path):
            with Image.open(preview_frame_path) as img:
                clamped, _ = clamp_crop_to_frame(updated["chat_crop"], img.width, img.height)
                updated["chat_crop"] = clamped
        reply = parsed.get("reply") or (
            f"Updated -> mode: {updated['silence_mode']}, margin: {updated['silence_margin']}, "
            f"chat_crop: {updated['chat_crop']}, zoom: {updated['gameplay_zoom']}x"
        )
        return updated, reply
    except Exception as e:
        return current_settings, f"Settings unchanged (LLM error: {e}). Is Ollama running at {OLLAMA_BASE_URL}?"


# ---------------------------------------------------------------------------
# Session state
# ---------------------------------------------------------------------------
def new_session() -> dict:
    return {
        "url": "",
        "raw_file": "",
        "preview_frame": "",
        "silence_sig": (),
        "prepared_input": "",
        "segments": None,
        "auto_segments": None,
        "export_sig": (),
        "horiz_out": "",
        "vert_out": "",
    }


def _render_pipeline(session: dict, settings: dict, progress: Callable[..., None] | None = None) -> tuple[str, str, str]:
    """Run trim + export with caching. Returns (horiz, vert, status_detail)."""
    raw = session["raw_file"]
    sig = silence_sig(settings)

    def _pct(frac, desc):
        if progress:
            progress(frac, desc=desc)

    # Trim cache: reuse prepared input + segments if silence params unchanged.
    if session["silence_sig"] == sig and session["prepared_input"]:
        prepared = session["prepared_input"]
        auto_segments = session.get("auto_segments")
        trim_msg = "Reusing cached trim."
    else:
        _pct(0.2, f"Trimming (mode={settings.get('silence_mode')})…")
        prepared, auto_segments, trim_msg = prepare_input(raw, settings)
        session["silence_sig"] = sig
        session["prepared_input"] = prepared
        session["auto_segments"] = auto_segments

    # Manual segment edits (if any) override the auto-detected keep regions.
    # The trim range is applied to whichever source is used.
    segments = resolve_effective_segments(auto_segments, settings, raw)
    session["segments"] = segments

    # Export cache: skip if input + segments + reframing all unchanged.
    esig = export_sig(prepared, segments, settings)
    quality = str(settings.get("quality", "standard") or "standard")
    if session.get("export_sig") == esig and session.get("export_quality") == quality \
       and session["horiz_out"] and session["vert_out"] \
       and os.path.exists(session["horiz_out"]) and os.path.exists(session["vert_out"]):
        return session["horiz_out"], session["vert_out"], f"{trim_msg} Reusing cached exports."
    _pct(0.4, "Exporting 16:9…")
    h, v = export_videos(
        prepared, settings, segments=segments,
        progress=(lambda f, **kw: _pct(0.4 + 0.6 * float(f),
                                       kw.get("desc") or "Rendering…")),
        quality=quality)
    session["export_sig"] = esig
    session["export_quality"] = quality
    session["horiz_out"] = h
    session["vert_out"] = v
    return h, v, trim_msg

