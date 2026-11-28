"""FastAPI backend for the ClipApp pipeline + Svelte UI.

The pipeline itself lives in clipapp.py (Gradio-free). This module exposes it
over HTTP, streams progress with Server-Sent Events, serves the rendered media,
and (in production) serves the built Svelte app from frontend/dist.

Run:
    uv run python -u server.py

(`server.py` also supports `uvicorn server:app --host 127.0.0.1 --port 7860`.)
"""

from __future__ import annotations

import json
import shutil
import os
import queue
import re
import threading
import time
import uuid
import webbrowser
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel

import clipapp as core
import uploader
import vodfinder

try:  # optional desktop notification
    from plyer import notification  # type: ignore
except Exception:  # pragma: no cover
    notification = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Open the UI once the server is actually listening — but ONLY when
    # explicitly requested (CLIPAPP_BROWSER=1). The native-window launcher
    # (app.py) shows the UI itself; tests and diagnostics run server.py
    # too, and every one of them used to pop the user's browser (fixed).
    if os.environ.get("CLIPAPP_BROWSER") == "1":
        def _open() -> None:
            try:
                webbrowser.open("http://127.0.0.1:7860")
            except Exception:
                pass

        threading.Timer(1.5, _open).start()
    yield


app = FastAPI(title="ClipApp", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:7860",
        "http://127.0.0.1:7860",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Single-user local state
# ---------------------------------------------------------------------------
_settings: dict[str, Any] = core.load_settings()
_session: dict[str, Any] = core.new_session()
_vod: dict[str, Any] = {}
_pipeline_lock = threading.Lock()


def _restore_session() -> None:
    """Recover the previous clip from disk so Re-Render works after a restart."""
    raw = core.DOWNLOADS / "input_clip.mp4"
    if raw.exists():
        _session["raw_file"] = str(raw)
    frame = core.DOWNLOADS / "preview_frame.png"
    if frame.exists():
        _session["preview_frame"] = str(frame)
    last = vodfinder.load_last_result()
    if last:
        _vod.update(last)


_restore_session()


@dataclass
class Job:
    id: str
    events: queue.Queue = field(default_factory=queue.Queue)
    finished: bool = False


_jobs: dict[str, Job] = {}
_jobs_lock = threading.Lock()

# --- activity tracking for the native launcher (app.py) --------------------
# ffmpeg subprocesses spawned by the core pipeline, so the window close
# handler can terminate in-flight encodes; plus a count of unfinished jobs.
_ffmpeg_procs: set = set()
_ffmpeg_procs_lock = threading.Lock()
_active_jobs = 0


def register_ffmpeg_proc(proc) -> None:
    with _ffmpeg_procs_lock:
        _ffmpeg_procs.add(proc)


def unregister_ffmpeg_proc(proc) -> None:
    with _ffmpeg_procs_lock:
        _ffmpeg_procs.discard(proc)


def _on_ffmpeg_proc(proc) -> None:
    """Hook for clipapp._run: track (or untrack) an in-flight ffmpeg process."""
    if proc is None:
        return
    with _ffmpeg_procs_lock:
        _ffmpeg_procs.add(proc)


def active_render_count() -> int:
    """Number of pipeline jobs unfinished (download/render/postfx/vod)."""
    return _active_jobs


def terminate_ffmpeg_children() -> int:
    """Terminate any in-flight ffmpeg encodes. Returns how many were killed."""
    with _ffmpeg_procs_lock:
        procs = list(_ffmpeg_procs)
        _ffmpeg_procs.clear()
    killed = 0
    for p in procs:
        try:
            p.kill()
            killed += 1
        except Exception:
            pass
    return killed


# Wire the core's ffmpeg tracking hook to this module's registry.
core._on_ffmpeg_proc = _on_ffmpeg_proc


def _bust() -> str:
    return str(int(time.time() * 1000))


def _media_urls() -> dict[str, str]:
    v = _bust()
    return {
        "preview": f"/media/preview.png?v={v}",
        "horizontal": f"/media/horizontal.mp4?v={v}",
        "vertical": f"/media/vertical.mp4?v={v}",
    }


def _frame_path() -> str | None:
    """Path to the raw preview frame, used by the drag-to-crop editor."""
    frame = _session.get("preview_frame")
    if frame and os.path.exists(frame):
        return frame
    fallback = core.DOWNLOADS / "preview_frame.png"
    return str(fallback) if fallback.exists() else None


def _frame_payload() -> dict[str, Any]:
    frame = _frame_path()
    if not frame:
        return {"frame": None, "frame_width": 0, "frame_height": 0}
    try:
        with Image.open(frame) as img:
            width, height = img.size
    except Exception:
        width, height = 0, 0
    return {
        "frame": f"/media/frame.png?v={_bust()}",
        "frame_width": width,
        "frame_height": height,
    }


def _render_preview() -> str | None:
    frame = _frame_path()
    if frame:
        try:
            core.draw_crop_preview(frame, _settings)
            return f"/media/preview.png?v={_bust()}"
        except Exception:
            return None
    return None


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------
class ProcessRequest(BaseModel):
    url: str


class SettingsRequest(BaseModel):
    settings: dict[str, Any]


class ChatRequest(BaseModel):
    message: str


class VodScanRequest(BaseModel):
    url: str
    refresh: bool = False


class VodSelectRequest(BaseModel):
    start: float
    end: float
    pad: float | None = None   # None = use the saved vod_pad default


class PostFxRequest(BaseModel):
    title: str = ""
    font: str = ""
    captions: bool = False


class UploadRequest(BaseModel):
    platforms: list[str]
    title: str
    description: str = ""
    tags: list[str] = []
    overrides: dict[str, dict[str, str]] = {}
    privacy: str = "public"
    tiktok_draft: bool = False


# ---------------------------------------------------------------------------
# Pipeline workers (run in a background thread, emit progress events)
# ---------------------------------------------------------------------------
def _emit(job: Job, kind: str, **payload: Any) -> None:
    job.events.put({"type": kind, **payload})


def _progress(job: Job):
    def cb(fraction: float, desc: str | None = None) -> None:
        _emit(job, "progress", fraction=float(fraction), message=desc or "")
    return cb


def _do_process(url: str, job: Job) -> dict[str, Any]:
    clean = (url or "").strip()
    if not clean:
        raise ValueError("Please enter a valid Twitch clip URL.")

    url_changed = (
        clean != _session.get("url")
        or not _session.get("raw_file")
        or not os.path.exists(_session.get("raw_file", ""))
    )
    if url_changed:
        _emit(job, "progress", fraction=0.05, message="Downloading clip…")
        raw = core.download_twitch_clip(clean)
        _session["url"] = clean
        _session["raw_file"] = raw
        _session["silence_sig"] = ()
        _session["prepared_input"] = ""
        _session["segments"] = None
        _session["auto_segments"] = None
        _session["export_sig"] = ()
        _session["vod_transcript_lines"] = None
        _session["overlay_chunk_offset"] = 0.0

        _emit(job, "progress", fraction=0.15, message="Detecting layout…")
        frame = core.extract_preview_frame(raw)
        _session["preview_frame"] = frame
        detected, detect_msg = core.auto_detect_layout_from_frame(frame, _settings)
        detected["manual_segments"] = None
        detected["video_start"] = 0.0
        detected["video_end"] = 0.0
        _settings.clear()
        _settings.update(detected)
        core.save_settings(_settings)
    else:
        _validate_input_file(_session["raw_file"])
        frame = _session.get("preview_frame") or core.extract_preview_frame(_session["raw_file"])
        _session["preview_frame"] = frame
        detect_msg = (
            f"Reusing downloaded clip (chat {_settings['chat_crop']}, "
            f"zoom {_settings['gameplay_zoom']}x)."
        )

    _emit(job, "progress", fraction=0.22, message="Drawing crop preview…")
    core.draw_crop_preview(frame, _settings)

    h, v, trim_msg = core._render_pipeline(_session, _settings, progress=_progress(job))
    status = (
        f"Done. {detect_msg} {trim_msg} | mode={_settings['silence_mode']}, "
        f"margin={_settings['silence_margin']}"
    )
    warning = core.check_vertical_chat_clip(
        v, _settings.get("chat_crop", ""), *_frame_dims_or_zero(_session))
    if warning:
        status += f" | ⚠ {warning}"
    _library_append(_library_snapshot_entry(url, status))
    return {"status": status, "horizontal": h, "vertical": v}


def _validate_input_file(path: str) -> None:
    """Raise a clear error when the working clip is truncated/corrupt.

    ffmpeg's 'moov atom not found' banner otherwise reaches the UI verbatim,
    which reads like a code bug rather than 'this file is broken'.
    """
    try:
        if core.probe_video_dims(path) == (0, 0):
            raise ValueError(
                "The loaded clip file appears to be corrupt or incomplete "
                f"({os.path.basename(path)}). Re-process the clip, or restore "
                "one from Recent clips above the studio.")
    except ValueError:
        raise
    except Exception:
        raise ValueError(
            "The loaded clip file appears to be corrupt or incomplete "
            f"({os.path.basename(path)}). Re-process the clip, or restore one "
            "from Recent clips above the studio.")


def _do_rerender(job: Job) -> dict[str, Any]:
    if not _session.get("raw_file") or not os.path.exists(_session.get("raw_file", "")):
        raise ValueError("No downloaded clip yet — paste a URL and click Download & Process first.")
    _validate_input_file(_session["raw_file"])

    frame = _session.get("preview_frame") or core.extract_preview_frame(_session["raw_file"])
    _session["preview_frame"] = frame
    core.draw_crop_preview(frame, _settings)

    h, v, trim_msg = core._render_pipeline(_session, _settings, progress=_progress(job))
    status = (
        f"Re-rendered. {trim_msg} | mode={_settings['silence_mode']}, "
        f"chat={_settings['chat_crop']}, zoom={_settings['gameplay_zoom']}x"
    )
    warning = core.check_vertical_chat_clip(
        v, _settings.get("chat_crop", ""), *_frame_dims_or_zero(_session))
    if warning:
        status += f" | ⚠ {warning}"
    _library_append(_library_snapshot_entry(_session.get("url", ""), status))
    return {"status": status, "horizontal": h, "vertical": v}


def _frame_dims_or_zero(session: dict) -> tuple[int, int]:
    """Source frame dims for the chat-clip check; (0,0) skips it."""
    frame = session.get("preview_frame")
    if not frame or not os.path.exists(frame):
        return (0, 0)
    try:
        from PIL import Image as _Image
        with _Image.open(frame) as img:
            return img.size
    except Exception:
        return (0, 0)


def _do_vod_select(job: Job, start: float, end: float, pad: float = 45.0) -> dict[str, Any]:
    """Download a padded VOD chunk, auto-frame it, trim silence, and render it."""
    info = _vod.get("video") or {}
    url = info.get("url") or ""
    if not url:
        raise ValueError("Run a VOD scan first, then pick a moment.")

    pad = max(0.0, min(300.0, float(pad)))
    video_duration = float(info.get("duration") or 0.0)
    chunk_start, chunk_end = vodfinder.section_bounds(start, end, video_duration, pad)
    context = f"{pad:.0f}s of context on each side" if pad > 0 else "no extra context"

    _emit(job, "progress", fraction=0.06, message=f"Downloading the moment with {context}…")
    raw = vodfinder.download_section(url, chunk_start, chunk_end)
    _session["url"] = url
    _session["raw_file"] = raw
    _session["silence_sig"] = ()
    _session["prepared_input"] = ""
    _session["segments"] = None
    _session["auto_segments"] = None
    _session["export_sig"] = ()
    _session["horiz_out"] = ""
    _session["vert_out"] = ""

    duration = core.probe_duration(raw)
    rel_start = max(0.0, min(duration, start - chunk_start))
    rel_end = max(rel_start, min(duration, end - chunk_start))
    if rel_end - rel_start < 0.5:  # guard against rounding at the chunk edge
        rel_end = min(duration, rel_start + 1.0)

    _emit(job, "progress", fraction=0.28, message="Detecting layout…")
    frame = core.extract_preview_frame(raw)
    _session["preview_frame"] = frame
    detected, detect_msg = core.auto_detect_layout_from_frame(frame, _settings)
    detected["manual_segments"] = None
    detected["video_start"] = 0.0
    detected["video_end"] = 0.0
    _settings.clear()
    _settings.update(detected)

    mode = _settings.get("silence_mode", "speech")
    _emit(job, "progress", fraction=0.4, message=f"Detecting speech ({mode})…")
    prepared, auto_segments, trim_msg = core.prepare_input(raw, _settings)
    _session["silence_sig"] = core.silence_sig(_settings)
    _session["prepared_input"] = prepared
    _session["auto_segments"] = auto_segments

    # Keep every speech section VAD found in the downloaded chunk — including
    # the context padding, not just the highlighted moment. The moment's own
    # speech always stays; context speech is added around it. Silence between
    # sections stays gray so it can be added back with one click.
    used_fallback = not auto_segments
    if used_fallback:
        manual = [[round(rel_start, 3), round(rel_end, 3)]]
        note = "No speech detected in the chunk, so the whole pick was kept."
    else:
        manual = [[round(s, 3), round(e, 3)] for s, e in auto_segments]
        moment_secs = sum(
            max(0.0, min(e, rel_end) - max(s, rel_start)) for s, e in auto_segments
        )
        ctx_secs = sum(e - s for s, e in auto_segments) - moment_secs
        note = (f"Kept {len(auto_segments)} speech section(s) — "
                f"{moment_secs:.1f}s in the moment + {ctx_secs:.1f}s of context speech.")
    _settings["manual_segments"] = manual
    core.save_settings(_settings)
    _session["segments"] = [(s, e) for s, e in manual]
    # Captions for the Post FX stage: transcript lines are VOD-absolute;
    # store the chunk offset so they can be mapped into chunk time.
    video_id = str(info.get("id") or "")
    transcript = vodfinder.load_transcript(video_id) if video_id else None
    _session["vod_transcript_lines"] = (transcript or {}).get("lines")
    _session["overlay_chunk_offset"] = float(chunk_start)
    core.draw_crop_preview(frame, _settings)

    _emit(job, "progress", fraction=0.52, message="Rendering the auto-framed clip…")

    def render_progress(frac: float, desc: str | None = None) -> None:
        _emit(
            job,
            "progress",
            fraction=0.52 + 0.48 * float(frac),
            message=desc or "Rendering…",
        )

    h, v, _ = core._render_pipeline(
        _session, _settings, progress=render_progress
    )
    kept_note = note
    status = (
        f"Loaded a {duration:.1f}s chunk around the {rel_end - rel_start:.1f}s "
        f"moment ({context}). {detect_msg} {trim_msg} {kept_note} Adjust the "
        "crops or trim, then Re-Render."
    )
    _library_append(_library_snapshot_entry(_session.get("url", ""), status))
    return {
        "status": status,
        "duration": duration,
        "open_editor": True,
        "horizontal": h,
        "vertical": v,
        "rendered": True,
    }


def _do_postfx(job: Job, spec: dict) -> dict[str, Any]:
    """Build the captioned vertical: resolve captions, then burn the overlay."""
    if not _session.get("raw_file") or not os.path.exists(_session.get("raw_file", "")):
        raise ValueError("No downloaded clip yet — process a clip first.")

    title = str(spec.get("title") or "").strip()
    font = str(spec.get("font") or "").strip()
    want_captions = bool(spec.get("captions"))
    caption_size = spec.get("caption_size")
    title_size = spec.get("title_size")
    caption_box = spec.get("caption_box")
    title_box = spec.get("title_box")
    caption_outline = spec.get("caption_outline")
    title_outline = spec.get("title_outline")
    caption_color = spec.get("caption_color")
    title_color = spec.get("title_color")

    if font:
        _settings["overlay_font"] = font
    else:
        # Empty font select = back to the automatic Dortmund->Impact default.
        _settings["overlay_font"] = ""
    _settings["caption_word_mode"] = bool(spec.get("word_mode", True))
    if isinstance(spec.get("outro_enabled"), bool):
        _settings["outro_enabled"] = spec["outro_enabled"]
    if isinstance(spec.get("extra_16x9"), bool):
        _settings["extra_16x9"] = spec["extra_16x9"]
    if isinstance(spec.get("outro_xfade"), (int, float)):
        _settings["outro_xfade"] = max(0.2, min(2.0, float(spec["outro_xfade"])))
    # Per-render outro override (dropped file). Empty string = default asset.
    opo = str(spec.get("outro_path_override") or "").strip()
    if opo:
        if os.path.exists(opo):
            _settings["outro_path"] = opo
        else:
            raise HTTPException(400, f"Outro override not found: {opo}")
    elif spec.get("outro_path_override") == "":
        _settings.pop("outro_path", None)
    _settings["overlay_title"] = title
    _settings["captions_enabled"] = want_captions
    if isinstance(caption_size, (int, float)) and 12 <= float(caption_size) <= 200:
        _settings["overlay_fontsize_caption"] = int(caption_size)
    if isinstance(title_size, (int, float)) and 12 <= float(title_size) <= 240:
        _settings["overlay_fontsize_title"] = int(title_size)
    if isinstance(caption_box, bool):
        _settings["overlay_caption_box"] = caption_box
    if isinstance(title_box, bool):
        _settings["overlay_title_box"] = title_box
    if isinstance(caption_outline, (int, float)) and 0 <= float(caption_outline) <= 20:
        _settings["overlay_outline_caption"] = int(caption_outline)
    if isinstance(title_outline, (int, float)) and 0 <= float(title_outline) <= 20:
        _settings["overlay_outline_title"] = int(title_outline)
    if isinstance(caption_color, str) and caption_color.strip():
        _settings["overlay_color_caption"] = caption_color.strip()
    if isinstance(title_color, str) and title_color.strip():
        _settings["overlay_color_title"] = title_color.strip()
    core.save_settings(_settings)

    raw = _session["raw_file"]
    duration = core.probe_duration(raw)

    captions: list[tuple[float, float, str]] = []
    if want_captions:
        lines = _session.get("vod_transcript_lines")
        offset = float(_session.get("overlay_chunk_offset") or 0.0)
        if lines:
            _emit(job, "progress", fraction=0.15, message="Mapping transcript captions…")
            captions = core.caption_windows_from_transcript(
                lines, offset, duration,
                fontsize=int(_settings.get("overlay_fontsize_caption", 34)))
        else:
            wav = core.ensure_caption_audio(raw)
            captions = core.transcribe_to_windows(
                wav, duration,
                # progress is called as progress(frac, desc="…") across the
                # core; accept any keyword name for the message.
                progress=lambda f, **kw: _emit(
                    job, "progress", fraction=0.15 + 0.35 * float(f),
                    message=kw.get("desc") or kw.get("message") or "Transcribing…"),
            )
        _emit(job, "progress", fraction=0.5,
              message=f"Rendering captioned clip ({len(captions)} caption(s))…")
    else:
        _emit(job, "progress", fraction=0.5, message="Rendering titled clip…")

    out = core.render_captioned_vertical(
        raw, _settings, _session.get("segments"), captions, title,
        variant="16:9" if _settings.get("extra_16x9") else "9:16")

    result = {
        "status": f"Post FX done: {os.path.basename(out)}",
        "captioned": "/media/vertical_captioned.mp4?v=" + _bust(),
    }
    if captions:
        # Suggested tags from the caption/transcript text we already have.
        lines = [{"start": s, "end": e, "text": t} for s, e, t in captions]
        result["suggested_tags"] = core.suggest_tags(lines, limit=6)
    return result


def _do_upload(job: Job, spec: dict) -> dict[str, Any]:
    """Fan an upload spec out to each platform, streaming per-platform events.

    Reference uploader functions via the module so tests can monkeypatch
    uploader.youtube_upload / uploader.tiktok_upload.
    """
    video_path = _current_vertical()
    platforms = [p for p in (spec.get("platforms") or []) if p in ("youtube", "tiktok")]
    title = str(spec.get("title") or "").strip()
    description = str(spec.get("description") or "")
    tags = [str(t) for t in (spec.get("tags") or [])]
    privacy = str(spec.get("privacy") or "public")
    overrides = spec.get("overrides") or {}
    if not platforms:
        raise RuntimeError("No platforms selected.")
    if not title and "youtube" in platforms:
        # TikTok needs only a description; YouTube requires a title.
        raise RuntimeError("Upload to YouTube needs a title.")

    results: dict[str, Any] = {}
    n = len(platforms)
    for i, p in enumerate(platforms):
        ov = overrides.get(p, {})
        p_title = str(ov.get("title") or title)
        p_desc = str(ov.get("description") or description)
        _emit(job, "progress", fraction=i / n, platform=p,
              message=f"Uploading to {p}…")
        try:
            if p == "youtube":
                vid = uploader.youtube_upload(
                    video_path, p_title, description=p_desc,
                    privacy=privacy, tags=tags,
                    progress=(lambda f, _b=i / n: _emit(
                        job, "progress", fraction=_b + 0.9 * float(f) / n,
                        platform="youtube")))
                results[p] = {"ok": True, "id": vid,
                              "url": f"https://youtu.be/{vid}"}
            else:
                uploader.tiktok_upload(
                    video_path, p_desc, tags=tags,
                    draft=bool(spec.get("tiktok_draft", False)),
                    progress=(lambda f, _b=i / n: _emit(
                        job, "progress", fraction=_b + 0.9 * float(f) / n,
                        platform="tiktok")))
                results[p] = {"ok": True,
                              "draft": bool(spec.get("tiktok_draft", False))}
            _emit(job, "platform_done", platform=p, **results[p])
        except Exception as exc:  # noqa: BLE001 - per-platform failure
            results[p] = {"ok": False, "error": str(exc)}
            _emit(job, "platform_error", platform=p, message=str(exc))

    ok = [p for p, r in results.items() if r.get("ok")]
    if not ok:
        raise RuntimeError(
            "All uploads failed: " + "; ".join(
                f"{p}: {results[p]['error']}" for p in results))
    try:
        os.remove(video_path)  # upload snapshot no longer needed
    except OSError:
        pass
    return {"status": f"Uploaded to {', '.join(ok)}", "results": results}


def _current_vertical() -> str:
    """The clip to upload: newest of the captioned and plain verticals.

    Preference by mtime, not existence — a stale captioned file from a
    previous clip must never shadow the fresh plain export (it would be
    published to the wrong video). Resolved once per upload job so both
    platforms get the same file, then snapshotted so a concurrent render
    can't truncate it mid-upload.
    """
    candidates = [
        core.EXPORTS / "vertical_9_16_captioned.mp4",
        core.EXPORTS / "vertical_9_16.mp4",
    ]
    existing = [c for c in candidates if c.exists()]
    if not existing:
        raise RuntimeError("No rendered vertical clip to upload — render one first.")
    newest = max(existing, key=lambda p: p.stat().st_mtime)
    snapshot = core.EXPORTS / ("upload_snapshot" + newest.suffix)
    shutil.copyfile(newest, snapshot)
    return str(snapshot)


def _do_youtube_auth(job: Job) -> None:
    """Run the YouTube OAuth flow; done payload confirms connection."""
    _emit(job, "progress", fraction=0.1, message="Opening browser for Google…")
    uploader._get_credentials()
    _emit(job, "done", ok=True,
          status="YouTube connected.", connected=uploader.creds_status())


@app.get("/api/uploads/status")
def uploads_status() -> dict[str, Any]:
    return {"connected": uploader.creds_status()}


@app.post("/api/uploads/tiktok_session")
def uploads_tiktok_session(body: dict[str, Any]) -> dict[str, Any]:
    sid = str(body.get("sessionid") or "").strip()
    if not sid:
        raise HTTPException(400, "sessionid is required")
    creds = uploader.load_creds()
    creds["tiktok_sessionid"] = sid
    uploader.save_creds(creds)
    return {"ok": True, "connected": uploader.creds_status()}


@app.post("/api/uploads/youtube_auth")
def uploads_youtube_auth() -> dict[str, Any]:
    return {"job_id": _start_job("youtube_auth")}


@app.post("/api/uploads")
def uploads_start(body: UploadRequest) -> dict[str, Any]:
    return {"job_id": _start_job(
        "upload", extra=body.model_dump())}


def _worker(job: Job, kind: str, url: str | None, extra: Any = None) -> None:
    try:
        if kind == "upload":
            # Serialize with renders: the vertical is (re)written in place by
            # renders, and a concurrent encode would truncate the file mid-upload.
            with _pipeline_lock:
                result = _do_upload(job, extra or {})
            _emit(job, "done", **result)
            return
        if kind == "youtube_auth":
            _do_youtube_auth(job)
            return

        if kind == "vod_scan":
            def vod_progress(frac: float, msg: str) -> None:
                _emit(job, "progress", fraction=float(frac), message=msg)

            result = vodfinder.scan(url or "", refresh=bool(extra), progress=vod_progress)
            _vod.clear()
            _vod.update(result)
            _emit(job, "done", **result)
            return

        with _pipeline_lock:
            if kind == "vod_select":
                result = _do_vod_select(
                    job,
                    float(extra["start"]),
                    float(extra["end"]),
                    float(extra.get("pad", 45.0)),
                )
            elif kind == "process":
                result = _do_process(url or "", job)
            elif kind == "postfx":
                result = _do_postfx(job, extra or {})
            else:
                result = _do_rerender(job)

        payload: dict[str, Any] = {
            "status": result["status"],
            "preview": "/media/preview.png?v=" + _bust(),
            "settings": _settings,
            "segments": _session.get("segments"),
            "auto_segments": _session.get("auto_segments"),
            **_frame_payload(),
        }
        if "captioned" in result:
            payload["captioned"] = result["captioned"]
        if kind == "vod_select":
            payload.update(
                horizontal="",
                vertical="",
                duration=result.get("duration", 0.0),
                open_editor=True,
            )
        else:
            payload.update(
                horizontal="/media/horizontal.mp4?v=" + _bust(),
                vertical="/media/vertical.mp4?v=" + _bust(),
            )
        _emit(job, "done", **payload)
        if notification and kind != "vod_scan":
            try:
                notification.notify(
                    title="ClipApp — render finished",
                    message=result["status"][:200],
                    app_name="ClipApp",
                    timeout=5,
                )
            except Exception:
                pass
    except Exception as exc:  # noqa: BLE001 - surface to the UI
        _emit(job, "error", message=str(exc))
    finally:
        global _active_jobs
        _active_jobs = max(0, _active_jobs - 1)
        job.finished = True
        job.events.put(None)


def _start_job(kind: str, url: str | None = None, extra: Any = None) -> str:
    global _active_jobs
    job_id = uuid.uuid4().hex
    job = Job(job_id)
    with _jobs_lock:
        _jobs[job_id] = job
    _active_jobs += 1
    threading.Thread(target=_worker, args=(job, kind, url, extra), daemon=True).start()
    return job_id


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True}


def _exports_fresh() -> bool:
    """True only when both exports exist and are newer than the loaded clip."""
    h = core.EXPORTS / "horizontal_16_9.mp4"
    v = core.EXPORTS / "vertical_9_16.mp4"
    if not (h.exists() and v.exists()):
        return False
    raw = _session.get("raw_file")
    if not raw or not os.path.exists(raw):
        return True
    try:
        newest_export = min(h.stat().st_mtime, v.stat().st_mtime)
        return newest_export >= os.path.getmtime(raw)
    except OSError:
        return False


@app.get("/api/state")
def state() -> dict[str, Any]:
    """Everything the UI needs on first load."""
    rendered = _exports_fresh()
    frame_info = _frame_payload()
    raw = _session.get("raw_file")
    duration = core.probe_duration(raw) if raw and os.path.exists(raw) else 0.0
    return {
        "settings": _settings,
        "defaults": core.DEFAULT_SETTINGS,
        "has_clip": bool(raw and os.path.exists(raw)),
        "has_preview": frame_info["frame"] is not None,
        "rendered": rendered,
        "url": _session.get("url", ""),
        "media": _media_urls(),
        "duration": duration,
        "segments": _session.get("segments"),
        "auto_segments": _session.get("auto_segments"),
        **frame_info,
    }


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    return {"settings": _settings}


@app.post("/api/settings")
def set_settings(body: SettingsRequest) -> dict[str, Any]:
    old_sig = core.detection_sig(_settings)
    # Merge partial payloads over the LIVE settings, not factory defaults:
    # clients send single-key updates (e.g. {vod_pad: 60} from the VOD screen),
    # and merging over DEFAULT would resurrect stale values the client's
    # snapshot didn't include — reverting another screen's recent save.
    merged = {**_settings, **(body.settings or {})}
    # Clamp the VOD +-context so a stray input can't set absurd pads.
    try:
        merged["vod_pad"] = max(0.0, min(300.0, float(merged.get("vod_pad", 45))))
    except (TypeError, ValueError):
        merged["vod_pad"] = 45.0
    # Single source of truth: sensitivity and threshold are two views of the
    # same number. Whichever the client sent explicitly wins; the other is
    # re-derived so the two controls can never disagree.
    sent = body.settings or {}
    try:
        if "vad_threshold" in sent and sent.get("vad_threshold") is not None:
            merged["vad_threshold"] = round(max(0.05, min(0.95, float(sent["vad_threshold"]))), 3)
            merged["silence_sensitivity"] = core.threshold_to_sensitivity(merged["vad_threshold"])
        elif "silence_sensitivity" in sent and sent.get("silence_sensitivity") is not None:
            merged["silence_sensitivity"] = max(0, min(100, int(sent["silence_sensitivity"])))
            merged["vad_threshold"] = core.sensitivity_to_threshold(merged["silence_sensitivity"])
    except (TypeError, ValueError):
        pass
    merged = core.migrate_threshold_settings(merged)
    new_sig = core.detection_sig(merged)
    if old_sig != new_sig:
        # Silence detection changed, so hand edits no longer describe the clip.
        merged["manual_segments"] = None
    _settings.clear()
    _settings.update(merged)
    core.save_settings(_settings)
    # Recompute the effective segments right away so the timeline reflects the
    # edit without waiting for a full re-render.
    _session["segments"] = core.resolve_effective_segments(
        _session.get("auto_segments"), _settings, _session.get("raw_file", ""))
    preview = _render_preview()
    return {
        "settings": _settings,
        "preview": preview,
        "segments": _session.get("segments"),
        "auto_segments": _session.get("auto_segments"),
    }


@app.post("/api/save_defaults")
def save_defaults(body: SettingsRequest) -> dict[str, Any]:
    """Save the given settings as the startup defaults.

    Persists them to settings.json (which is the defaults source at boot) and
    applies them to the live session. Reset-to-defaults still restores the
    built-in DEFAULT_SETTINGS.
    """
    # Merge the payload over the CURRENT live settings — not over
    # DEFAULT_SETTINGS. The old DEFAULT-merge resurrected manual_segments=None
    # (and any other session key), so the next generate re-resolved the trim
    # to the auto-detected cuts — "my manual cuts reverted".
    allowed = {**_settings, **(body.settings or {})}
    # Persist: load existing disk settings, apply, write back.
    disk = core.load_settings()
    disk.update(allowed)
    core.save_settings(disk)
    # Apply live too.
    _settings.clear()
    _settings.update(disk)
    # Keep the session's effective trim consistent with the restored settings.
    _session["segments"] = core.resolve_effective_segments(
        _session.get("auto_segments"), _settings, _session.get("raw_file", ""))
    return {"ok": True, "settings": _settings}


@app.post("/api/reset")
def reset() -> dict[str, Any]:
    _settings.clear()
    _settings.update(core.DEFAULT_SETTINGS)
    core.save_settings(_settings)
    _session["segments"] = None
    _session["auto_segments"] = None
    preview = _render_preview()
    return {"settings": _settings, "preview": preview, "message": "Settings reset to defaults."}


@app.post("/api/chat")
def chat(body: ChatRequest) -> dict[str, Any]:
    message = (body.message or "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="Empty message.")
    old_sig = core.detection_sig(_settings)
    updated, reply = core.parse_llm_command(message, _settings, _session.get("preview_frame"))
    new_sig = core.detection_sig(updated)
    if old_sig != new_sig:
        updated["manual_segments"] = None
    _settings.clear()
    _settings.update(updated)
    core.save_settings(_settings)
    preview = _render_preview()
    return {"settings": _settings, "reply": reply, "preview": preview}


@app.post("/api/process")
def process(body: ProcessRequest) -> dict[str, str]:
    return {"job_id": _start_job("process", body.url)}


@app.post("/api/rerender")
def rerender() -> dict[str, str]:
    return {"job_id": _start_job("rerender")}


@app.post("/api/postfx")
def postfx(body: PostFxRequest) -> dict[str, str]:
    return {
        "job_id": _start_job(
            "postfx", None,
            {"title": body.title, "font": body.font, "captions": body.captions},
        )
    }


@app.post("/api/calibrate_silence")
def calibrate_silence() -> dict[str, Any]:
    """Sample the current clip's audio, auto-pick a VAD threshold from the
    voice-probability distribution, and save it as vad_threshold."""
    raw = _session.get("raw_file")
    if not raw or not os.path.exists(raw):
        return {"ok": False, "error": "No clip loaded."}
    try:
        # Analyze up to the first 120s — plenty for a bimodal split.
        wav = core.ensure_caption_audio(raw)
        audio = core.load_wav_16k_mono(wav)
        if len(audio) > 16000 * 120:
            audio = audio[: 16000 * 120]
        model = core.get_vad_model()
        _, probs = model.speech_timestamps(audio, return_probs=True)
        t = core.calibrate_vad_threshold(probs)
        _settings["vad_threshold"] = round(t, 3)
        core.save_settings(_settings)
        return {"ok": True, "threshold": round(t, 3)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


@app.get("/api/vod_thumb")
def vod_thumb(video_id: str, t: float) -> Any:
    """One preview frame from the cached VOD chunk for the moment hover."""
    if not video_id:
        raise HTTPException(404, "No video id.")
    t = max(0.0, min(t, 3600 * 12))
    cache = vodfinder._cache_dir(video_id)
    safe = f"thumb_{int(t * 2)}.jpg"
    dest = cache / safe
    try:
        if not dest.exists() or dest.stat().st_size == 0:
            try:
                vodfinder.grab_frame(video_id, t, dest)
            except FileNotFoundError:
                # No cached chunk (nothing opened yet): fall back to the
                # video-level thumbnail so the hover still previews something.
                fallback = cache / "thumb_video.jpg"
                if not fallback.exists() or fallback.stat().st_size == 0:
                    vodfinder.fetch_video_thumb(video_id, fallback)
                return FileResponse(fallback, media_type="image/jpeg")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(404, "No cached VOD chunk to grab from.")
    if not dest.exists() or dest.stat().st_size == 0:
        raise HTTPException(404, "Frame grab failed.")
    return FileResponse(dest, media_type="image/jpeg")


@app.post("/api/outro_upload")
async def outro_upload(request: Request) -> dict[str, Any]:
    """Accept an uploaded outro video (browser drop has no real path)."""
    try:
        data = await request.body()
        if not data or len(data) < 1024:
            return {"ok": False, "error": "Empty upload."}
        if len(data) > 500 * 1024 * 1024:
            return {"ok": False, "error": "Outro too large (>500MB)."}
        dest = core.DOWNLOADS / "outro_override.mp4"
        dest.write_bytes(data)
        return {"ok": True, "path": str(dest)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


# --- Clip library (Task 3): snapshot recent sessions for one-click reload ---
_LIBRARY_PATH = core.DOWNLOADS / "library.json"
_LIBRARY_MAX = 12


def _library_snapshot_entry(url: str, status: str) -> dict[str, Any]:
    """One library entry: a private COPY of the current input + settings copy.

    The working file gets overwritten by every new clip, so storing its path
    would alias every history entry to the same (latest) bytes. Copy the
    source into downloads/library/<n>_input.mp4 instead.
    """
    raw = _session.get("raw_file") or ""
    stored = raw
    if raw and os.path.exists(raw):
        libdir = core.DOWNLOADS / "library"
        libdir.mkdir(parents=True, exist_ok=True)
        stored = str(libdir / f"{int(time.time())}_input.mp4")
        try:
            shutil.copyfile(raw, stored)
        except Exception:
            stored = raw  # fall back to the path if the copy fails
    entry: dict[str, Any] = {
        "ts": time.time(),
        "url": url,
        "input": stored,
        "settings": {k: v for k, v in _settings.items()
                     if isinstance(v, (str, int, float, bool, list, dict, type(None)))},
        "status": status,
    }
    vert = core.EXPORTS / "vertical_9_16.mp4"
    if vert.exists():
        entry["has_vertical"] = True
    return entry


def _library_append(entry: dict[str, Any]) -> None:
    try:
        items: list[dict[str, Any]] = []
        if _LIBRARY_PATH.exists():
            try:
                items = json.loads(_LIBRARY_PATH.read_text(encoding="utf-8"))
            except Exception:
                items = []
        items.insert(0, entry)
        evicted = items[_LIBRARY_MAX:]
        items = items[:_LIBRARY_MAX]
        # Delete the private copies of evicted entries (they are never the
        # working file, so removal is always safe).
        libdir = str(core.DOWNLOADS / "library")
        for it in evicted:
            p = str(it.get("input") or "")
            if p.startswith(libdir) and os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        _LIBRARY_PATH.write_text(json.dumps(items, indent=1), encoding="utf-8")
    except Exception:
        pass  # library is a convenience; never break processing over it


@app.get("/api/library")
def library_list() -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    if _LIBRARY_PATH.exists():
        try:
            items = json.loads(_LIBRARY_PATH.read_text(encoding="utf-8"))
        except Exception:
            items = []
    out = []
    for i, it in enumerate(items):
        exists = bool(it.get("input")) and os.path.exists(it["input"])
        out.append({
            "index": i,
            "ts": it.get("ts"),
            "url": it.get("url"),
            "status": it.get("status", ""),
            "available": exists,
            "has_vertical": bool(it.get("has_vertical")),
        })
    return {"items": out}


@app.post("/api/library/load")
def library_load(spec: dict[str, Any]) -> dict[str, Any]:
    idx = int(spec.get("index", -1))
    items: list[dict[str, Any]] = []
    if _LIBRARY_PATH.exists():
        try:
            items = json.loads(_LIBRARY_PATH.read_text(encoding="utf-8"))
        except Exception:
            items = []
    if not (0 <= idx < len(items)):
        raise HTTPException(404, "Library entry not found.")
    it = items[idx]
    src = str(it.get("input") or "")
    if not src or not os.path.exists(src):
        return {"ok": False,
                "error": "That clip's source file is gone (cleaned up). Re-download it."}
    dst = core.DOWNLOADS / "input_clip.mp4"
    try:
        if os.path.abspath(src) != os.path.abspath(str(dst)):
            shutil.copyfile(src, dst)
    except shutil.SameFileError:
        pass  # source already is the working file
    saved = it.get("settings") or {}
    _settings.clear()
    _settings.update({**core.DEFAULT_SETTINGS, **saved})
    core.save_settings(_settings)
    _session.clear()
    _session["raw_file"] = str(dst)
    _session["horiz_out"] = str(core.EXPORTS / "horizontal_16_9.mp4")
    _session["vert_out"] = str(core.EXPORTS / "vertical_9_16.mp4")
    return {"ok": True, "url": it.get("url", ""),
            "settings": _settings}


@app.get("/api/waveform")
def waveform() -> dict[str, Any]:
    """Loudness + voice-probability buckets for the timeline (cached).

    Also caches the RAW per-frame probabilities in the session so the
    threshold preview reuses them (one VAD pass per clip).
    """
    raw = _session.get("raw_file")
    if not raw or not os.path.exists(raw):
        return {"buckets": [], "probs": []}
    try:
        if _session.get("vad_probs_key") != raw:
            wav = core.ensure_caption_audio(raw)
            audio = core.load_wav_16k_mono(wav)
            model = core.get_vad_model()
            _, raw_probs = model.speech_timestamps(audio, return_probs=True)
            _session["vad_probs"] = raw_probs
            _session["vad_probs_key"] = raw
        probs = core.pool_probs_max(_session.get("vad_probs") or [], buckets=600)
    except Exception:
        probs = []
    try:
        return {"buckets": core.audio_peaks(raw, buckets=600), "probs": probs}
    except Exception:
        return {"buckets": [], "probs": probs}


@app.post("/api/threshold_preview")
def threshold_preview(spec: dict[str, Any]) -> dict[str, Any]:
    """Engine-true keep-boxes for a candidate threshold.

    Re-thresholds the session's cached raw probabilities through the exact
    same padding/merging the detection path uses — what you preview is what
    a re-render produces.
    """
    raw = _session.get("raw_file")
    if not raw or not os.path.exists(raw):
        return {"ok": False, "error": "No clip loaded."}
    probs = _session.get("vad_probs")
    if not probs:
        return {"ok": False, "error": "No VAD probabilities cached yet."}
    try:
        t = float(spec.get("threshold", 0.5))
    except (TypeError, ValueError):
        return {"ok": False, "error": "Bad threshold."}
    t = max(0.01, min(0.99, t))
    segs = core.threshold_probs_to_segments(probs, t, _settings)
    total = sum(e - s for s, e in segs)
    return {"ok": True, "threshold": round(t, 3),
            "segments": [[round(s, 3), round(e, 3)] for s, e in segs],
            "total": round(total, 2)}


@app.get("/api/fonts")
def fonts() -> dict[str, Any]:
    return {"fonts": core.list_fonts()}


@app.get("/media/vertical_captioned.mp4")
def media_vertical_captioned() -> FileResponse:
    return _file(core.EXPORTS / "vertical_9_16_captioned.mp4")


@app.get("/api/vod")
def vod_state() -> dict[str, Any]:
    return {"scan": _vod or None}


@app.post("/api/vod/scan")
def vod_scan(body: VodScanRequest) -> dict[str, str]:
    url = (body.url or "").strip()
    if not re.match(r"^https?://", url):
        raise HTTPException(status_code=400, detail="Paste a full video URL (https://…).")
    return {"job_id": _start_job("vod_scan", url, bool(body.refresh))}


@app.post("/api/vod/select")
def vod_select(body: VodSelectRequest) -> dict[str, str]:
    if not _vod:
        raise HTTPException(status_code=400, detail="Run a VOD scan first.")
    start = max(0.0, float(body.start))
    end = float(body.end)
    if end - start < 1.0:
        raise HTTPException(status_code=400, detail="Pick a moment at least 1 second long.")
    if end - start > 600.0:
        raise HTTPException(status_code=400, detail="That section is longer than 10 minutes.")
    pad = float(body.pad) if body.pad is not None else float(
        _settings.get("vod_pad", 45.0)
    )
    pad = max(0.0, min(300.0, pad))
    return {
        "job_id": _start_job(
            "vod_select", None, {"start": start, "end": end, "pad": pad}
        )
    }


@app.get("/api/jobs/{job_id}/events")
def job_events(job_id: str) -> StreamingResponse:
    job = _jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown job.")

    def stream():
        while True:
            item = job.events.get()
            if item is None:
                break
            yield "data: " + json.dumps(item) + "\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Media
# ---------------------------------------------------------------------------
def _file(path) -> FileResponse:
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Not rendered yet.")
    return FileResponse(path, headers={"Cache-Control": "no-store"})


@app.get("/media/preview.png")
def media_preview() -> FileResponse:
    return _file(core.DOWNLOADS / "crop_preview.png")


@app.get("/media/frame.png")
def media_frame() -> FileResponse:
    frame = _frame_path()
    if not frame:
        raise HTTPException(status_code=404, detail="No preview frame yet.")
    return _file(frame)


@app.get("/media/horizontal.mp4")
def media_horizontal() -> FileResponse:
    return _file(core.EXPORTS / "horizontal_16_9.mp4")


@app.get("/media/vertical.mp4")
def media_vertical() -> FileResponse:
    return _file(core.EXPORTS / "vertical_9_16.mp4")


# ---------------------------------------------------------------------------
# Static Svelte build (mounted last so /api and /media win)
# ---------------------------------------------------------------------------
_FRONTEND = core.ROOT / "frontend" / "dist"
if _FRONTEND.is_dir():
    app.mount("/", StaticFiles(directory=str(_FRONTEND), html=True), name="frontend")
else:  # pragma: no cover - dev convenience
    @app.get("/")
    def no_build() -> JSONResponse:
        return JSONResponse(
            {
                "detail": "Frontend not built. Run `npm install && npm run build` in frontend/, "
                "or use the Vite dev server with `npm run dev`."
            },
            status_code=503,
        )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=7860)
