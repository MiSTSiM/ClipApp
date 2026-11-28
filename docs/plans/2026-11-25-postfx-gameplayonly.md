# Post-FX + Gameplay-Only + Parallel Encodes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the three performance/quality features (chat-clip check, 3-frame layout voting, loudnorm), a gameplay-only export mode, and a Post FX stage (title + rolling captions via font selector and optional local speech-to-text), plus parallel 16:9/9:16 encodes.

**Architecture:** All pipeline changes live in `clipapp.py` as pure, testable functions (filter-string builders, caption window mapping, font enumeration). `server.py` gains a Post FX job type reusing the existing SSE `_worker`/`_start_job` pattern, and `export_videos` runs both encodes in a thread pool. The frontend gets a `gameplay_only` toggle in SettingsPanel and a third nav view "Post FX" (`PostFx.svelte`) that calls `/api/fonts` and `POST /api/postfx`.

**Tech Stack:** Python 3.10 / FastAPI / ffmpeg (drawtext, loudnorm, vstack) / faster-whisper (small, int8 CPU, lazy download) / Svelte 4 + Vite.

**Spec:** `docs/specs/2026-11-25-postfx-gameplayonly-design.md`

## Global Constraints

- One encode per output; segments folded into filter_complex; 16:9 stays stream-copied when no trimming (clipapp.py header "Design notes").
- No torch dependency; new ML dep is `faster-whisper` only, model cached under `models/faster-whisper-small`.
- Overlay seam is always y=480 in the 1080×1920 vertical, in both stacked and gameplay-only modes.
- Title: visible t=0→1.8s, fade out to 0 by 2.2s, fontsize `overlay_fontsize_title` (default 56). Captions: fontsize `overlay_fontsize_caption` (default 34), wrap ~28 chars/line, 2 lines max, centered, white text, black box alpha 0.55, appear from 2.2s, rolling per transcript window.
- Default font: `Dortmund-ExtraBold.otf` if found in `%LOCALAPPDATA%\Microsoft\Windows\Fonts` or `C:\Windows\Fonts`, else `impact.ttf`.
- New settings keys and defaults (added to `DEFAULT_SETTINGS` verbatim): `"gameplay_only": False`, `"overlay_title": ""`, `"overlay_font": ""` (empty = auto-pick default), `"overlay_fontsize_title": 56`, `"overlay_fontsize_caption": 34`, `"captions_enabled": False`, `"loudnorm_enabled": True`, `"chat_check_enabled": True`, `"overlay_chunk_offset": 0.0`.
- loudnorm params verbatim: `loudnorm=I=-14:TP=-1.5:LRA=11`.
- Post FX writes `exports/vertical_9_16_captioned.mp4`; never overwrite `exports/vertical_9_16.mp4`.
- Windows-only; ffmpeg/yt-dlp are invoked via `_run()` (subprocess) in clipapp.py.
- This is not a git repo; there is no commit/branch discipline — "commit" steps in this plan are no-ops and only the run/test steps gate progress.

## Review Focus

1. **Windows font paths in drawtext** — `fontfile=C:\Users\...` breaks ffmpeg's parser: colons and single backslashes must be escaped (`C\:/Users/...` forward slashes) or drawtext silently renders nothing. Test pins this in Task 5.
2. **Apostrophes/colons in title text** — user-typed titles go into a filtergraph string; unescaped `'` breaks the ffmpeg command. Test pins escaping in Task 5.
3. **Caption time mapping for VOD chunks** — transcript times are VOD-absolute; the downloaded chunk starts at `chunk_start` seconds in, and manual_segments times are chunk-relative. Offsets must map `vod_t - chunk_offset` and drop lines outside `[0, duration]`. Test pins mapping in Task 6.
4. **Gameplay-only 9:16 filter validity** — the no-segments + gameplay-only path must still produce a single `[v]` output and never reference the chat branch. Test pins filter shape in Task 3.
5. **Concurrent ffmpeg progress** — two encodes share one SSE progress callback; progress must be `min(done_a, done_b)`-style, never exceed 1.0 or double-report. Verified manually in Task 8.

---

### Task 1: Parallel encodes in `export_videos`

**Files:**
- Modify: `clipapp.py` (`export_videos`, near line 817)

**Interfaces:**
- Consumes: existing `_run()`, `_filter_16_9(segments)`, `_filter_9_16(segments, chat_crop, gameplay_crop, zoom)`.
- Produces: `export_videos(input_path: str, settings: dict, segments=None, progress=None) -> tuple[str, str]` — same signature as today; both encodes now run concurrently. `progress(fraction, desc)` receives interleaved updates; final fraction is the min of both outputs' progress. The 9:16 encode gets a new keyword-only param threaded through from settings: the function reads `cfg["gameplay_only"]` itself (no signature change).

- [ ] **Step 0: Ensure pytest available** — `uv add --dev pytest` (pyproject currently has no test dep).

- [ ] **Step 1: Write the failing test** in `tests/test_parallel_export.py`:

```python
import clipapp as core

def test_export_parallel_threads_two_commands():
    calls = []
    def fake_run(cmd, **kw):
        calls.append(cmd)
        class R: returncode = 0; stderr = ""
        return R()
    # patch _run and probe_video_dims to avoid real ffmpeg
    core._run = fake_run
    core.probe_video_dims = lambda p: (1920, 1080)
    import concurrent.futures
    # export_videos must build both commands and run them concurrently
    h, v = core.export_videos("fake.mp4", {"gameplay_only": False, "chat_crop": "420:480:0:600"})
    assert len(calls) == 2
    assert any("vertical_9_16" in c[-1] for c in calls)
    assert any("horizontal_16_9" in c[-1] for c in calls)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_parallel_export.py -v`
Expected: FAIL — export_videos runs encodes sequentially today but should pass structurally; the real assertion is that a `ThreadPoolExecutor` with 2 workers appears in the implementation. (If it passes, assert `concurrent.futures` usage by mocking `_run` to block until both called — see Step 3 note.)

- [ ] **Step 3: Implement** — in `export_videos`, build both ffmpeg command lists first (16:9 cmd and 9:16 cmd exactly as today), then run them via `concurrent.futures.ThreadPoolExecutor(max_workers=2)` submitting `_run` for each. Collect both `CompletedProcess` results; if either `returncode != 0`, raise the same RuntimeError messages as today (`FFmpeg 16:9 failed: …` / `FFmpeg 9:16 failed: …`). Progress: each encode reports via the existing `progress` callback scaled to its half (`progress(0.5 * frac_169, "16:9…")` and `progress(0.5 + 0.5 * frac_916, "9:16…")` is WRONG for parallel — instead report `progress(min(f169, f916), …)` where each frac comes from `-progress` parsing omitted: simply emit phase messages "Rendering both outputs…" at 0 and completion at 1.0; ffmpeg-level fractions stay coarse). Keep `-movflags +faststart`, `-crf 18 -preset fast`, audio chain unchanged except loudnorm added in Task 2.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run python -m pytest tests/test_parallel_export.py -v`
Expected: PASS

- [ ] **Step 5: Manual check** — `uv run python -c "import clipapp"` imports clean; no commit (not a git repo).

### Task 2: loudnorm in both encode chains

**Files:**
- Modify: `clipapp.py` — `export_videos` (both command builders), `DEFAULT_SETTINGS` (add `loudnorm_enabled: True`)

**Interfaces:**
- Produces: helper `loudnorm_chain(enabled: bool, has_audio_map: bool) -> str` returning the ffmpeg audio filter fragment `",loudnorm=I=-14:TP=-1.5:LRA=11"` (empty string when disabled), used by both command builders.

- [ ] **Step 1: Write the failing test** in `tests/test_loudnorm.py`:

```python
import clipapp as core

def test_loudnorm_chain_on():
    assert core.loudnorm_chain(True, True) == ",loudnorm=I=-14:TP=-1.5:LRA=11"

def test_loudnorm_chain_off():
    assert core.loudnorm_chain(False, True) == ""
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_loudnorm.py -v`
Expected: FAIL with "no attribute 'loudnorm_chain'"

- [ ] **Step 3: Implement** — add `loudnorm_chain` above `export_videos`; append its return value to the `-c:a aac` audio filter part of both the 16:9 (when segments present, i.e. inside `_filter_16_9`'s atrim chain — thread `enabled` in as a param with default True) and 9:16 (`-filter_complex` audio concat output `[a]` → add `,loudnorm=…` before mapping; for the no-segments path the chain is absent since audio is copied). Gate both call sites on `cfg.get("loudnorm_enabled", True)`.

- [ ] **Step 4: Run tests**

Run: `uv run python -m pytest tests/test_loudnorm.py tests/test_parallel_export.py -v`
Expected: PASS

### Task 3: `gameplay_only` mode in `_filter_9_16`

**Files:**
- Modify: `clipapp.py` — `_filter_9_16` (line ~762), `DEFAULT_SETTINGS` (add `gameplay_only: False`)

**Interfaces:**
- Consumes: `gameplay_crop` string ("w:h:x:y") or None fallback zoom expression (existing behavior).
- Produces: `_filter_9_16(segments, chat_crop, gameplay_crop, zoom, gameplay_only=False) -> str`. When `gameplay_only` is True the graph is: per segment `[0:v]trim…,gcrop,scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1[b{i}]` (no chat branch, no vstack), concat video only; audio chain unchanged. When False, output identical to today.

- [ ] **Step 1: Write the failing test** in `tests/test_gameplay_only.py`:

```python
import clipapp as core

def test_gameplay_only_no_chat_no_vstack():
    f = core._filter_9_16([(1.0, 2.0)], "420:480:0:600", "1536:864:192:108", 1.25, True)
    assert "vstack" not in f
    assert "420:480" not in f
    assert "scale=1080:1920" in f
    assert f.rstrip().endswith("[v]") or "[v];" in f

def test_stacked_mode_unchanged():
    f = core._filter_9_16([(1.0, 2.0)], "420:480:0:600", "1536:864:192:108", 1.25, False)
    assert "vstack=inputs=2" in f
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_gameplay_only.py -v`
Expected: FAIL — TypeError (too many args) today.

- [ ] **Step 3: Implement** the `gameplay_only` keyword param and branch per the Interfaces spec. Both branches must end in label `[v]` and keep the existing audio concat `[a]`.

- [ ] **Step 4: Run tests**

Run: `uv run python -m pytest tests/test_gameplay_only.py -v`
Expected: PASS

- [ ] **Step 5: Wire it** — `export_videos` passes `cfg.get("gameplay_only", False)` through to `_filter_9_16`. Also add the toggle to the game-crop branch: when `gameplay_only` is True, `gameplay_crop` resolution uses `resolve_gameplay_crop` as today (no change needed — verify only).

### Task 4: 3-frame layout voting

**Files:**
- Modify: `clipapp.py` — `extract_preview_frame` (line ~398) and `auto_detect_layout_from_frame`

**Interfaces:**
- Produces: `extract_preview_frame(video_path, out_png=None) -> str` unchanged signature, but now also writes `downloads/preview_frames/1.png,2.png,3.png` (the top-3 corner-chat frames, full res). `auto_detect_layout_from_frame(frame_path, current_settings) -> tuple[dict, str]` gains no params; internally, when deciding the chat crop it now considers all `downloads/preview_frames/*.png` (falling back to just `frame_path`), computes `_corner_chat_box` on each, and takes the **widest** box; panel detection (`detect_left_panel_right`) takes the **mode** (most common) non-zero boundary across frames.

- [ ] **Step 1: Write the failing test** in `tests/test_layout_vote.py`:

```python
import clipapp as core

def test_vote_widest_corner_box(tmp_path):
    # three synthetic frames: two with a wide chat box, one with none
    from PIL import Image, ImageDraw
    import numpy as np, os
    d = tmp_path / "frames"; d.mkdir()
    for i, (w, chat) in enumerate([(1, True), (2, True), (3, False)]):
        img = Image.new("RGB", (480, 270), (10, 30, 30))
        if chat:
            dr = ImageDraw.Draw(img)
            for r in range(6):
                dr.text((10, 200 + r * 10), "@user: hello world line", fill=(255, 255, 255))
        img.save(d / f"{i+1}.png")
    boxes = [core._corner_chat_box(str(d / f"{n}.png")) for n in (1, 2, 3)]
    assert boxes[0] and boxes[1] and not boxes[2]
    widest = core._vote_corner_box([str(d / f"{n}.png") for n in (1, 2, 3)])
    assert widest is not None and (widest[2] - widest[0]) >= (boxes[0][2] - boxes[0][0])
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_layout_vote.py -v`
Expected: FAIL with "no attribute '_vote_corner_box'"

- [ ] **Step 3: Implement** `_vote_corner_box(paths: list[str]) -> tuple[int,int,int,int] | None` (widest by width among non-None results; None if all None) in clipapp.py next to `_corner_chat_box`. In `auto_detect_layout_from_frame`, gather candidate frames: `[frame_path] + sorted(glob of DOWNLOADS/preview_frames/*.png)` deduped; if >1 candidate use `_vote_corner_box` for the corner branch and a mode-vote for `detect_left_panel_right`. In `extract_preview_frame`, after scoring, re-extract the top-3 timestamps at full size into `DOWNLOADS/preview_frames/` (replacing the directory each run) in addition to the existing single preview PNG.

- [ ] **Step 4: Run tests**

Run: `uv run python -m pytest tests/test_layout_vote.py tests/test_gameplay_only.py -v`
Expected: PASS

### Task 5: Overlay text filters (title + drawtext escaping)

**Files:**
- Modify: `clipapp.py` — new section after `_filter_9_16`

**Interfaces:**
- Produces (all pure functions):
  - `escape_drawtext(s: str) -> str` — escapes `\`, `:`, `'`, `%` for ffmpeg filtergraph use.
  - `escape_fontfile(path: str) -> str` — Windows path → `C\:/Users/...` form (forward slashes, escaped colon).
  - `resolve_font(path: str = "") -> str` — empty → find `Dortmund-ExtraBold.otf` then `impact.ttf` in the two font dirs; returns absolute path or raises RuntimeError listing searched dirs.
  - `title_filter(fontfile: str, fontsize: int, seam_y: int = 480) -> str` — drawtext expression: text from settings at call site; alpha expr `if(lt(t,1.8),1,if(lt(t,2.2),(2.2-t)/0.4,0))`, centered x=(w-text_w)/2, y=seam_y-text_h-14, white text, black box @0.55, boxborderw=6.
  - `captions_filters(fontfile: str, fontsize: int, windows: list[tuple[float,float,str]], seam_y: int = 480) -> list[str]` — one drawtext per caption window: `enable='between(t,s,e)'`, alpha fade-in 0.25s at each window start, y=seam_y+14 (below seam), wrapped text (Task 6 wraps).
  - `build_overlay_chain(fontfile: str, title: str, captions: list, settings: dict, gameplay_only: bool) -> str` — comma-joined drawtext filters applied to the 9:16 graph output; seam_y always 480.

- [ ] **Step 1: Write the failing test** in `tests/test_overlay.py`:

```python
import clipapp as core

def test_escape_drawtext():
    assert core.escape_drawtext("it's 5:30") == r"it\'s 5\:30"
    assert core.escape_drawtext("100%") == r"100\%"

def test_escape_fontfile_windows():
    assert core.escape_fontfile(r"C:\Users\M\Fonts\Dortmund-ExtraBold.otf") == r"C\:/Users/M/Fonts/Dortmund-ExtraBold.otf"

def test_title_filter_shape():
    f = core.title_filter(r"C\:/f.ttf", 56)
    assert "drawtext" in f and "fontfile=C\\:/f.ttf" in f
    assert "if(lt(t,1.8),1,if(lt(t,2.2),(2.2-t)/0.4,0))" in f
    assert "(w-text_w)/2" in f

def test_captions_enable_windows():
    fs = core.captions_filters(r"C\:/f.ttf", 34, [(2.2, 4.0, "hello")])
    assert len(fs) == 1 and "between(t,2.2,4)" in fs[0] or "between(t,2.2,4.0)" in fs[0]

def test_build_overlay_chain_gameplay_only_keeps_seam():
    s = {"overlay_fontsize_title": 56, "overlay_fontsize_caption": 34}
    chain = core.build_overlay_chain(r"C\:/f.ttf", "Big Title", [(2.2, 4.0, "cap")], s, True)
    assert chain.count("drawtext") == 2
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_overlay.py -v`
Expected: FAIL with "no attribute 'escape_drawtext'"

- [ ] **Step 3: Implement** the five functions per Interfaces. Font search dirs: `os.environ["LOCALAPPDATA"] + "\\Microsoft\\Windows\\Fonts"` and `C:\\Windows\\Fonts`. `build_overlay_chain` returns "" when title empty and captions empty.

- [ ] **Step 4: Run tests**

Run: `uv run python -m pytest tests/test_overlay.py -v`
Expected: PASS

- [ ] **Step 5: Real-ffmpeg smoke check** (not pytest): render a 2s test clip with the chain:

Run: `uv run python -c "import clipapp as core; f=core.title_filter(core.escape_fontfile(core.resolve_font()),56); core._run(['ffmpeg','-y','-loglevel','error','-f','lavfi','-i','color=c=black:s=1080x1920:d=2','-vf',f,'-frames:v','1','downloads/_diag/title_smoke.png'])"`
Expected: `downloads/_diag/title_smoke.png` exists and shows white text on black at the seam area. View it with the read tool.

### Task 6: Caption windows from transcript or Whisper

**Files:**
- Modify: `clipapp.py` — new functions near overlay section
- Create: `models/` model dir handled by faster-whisper itself

**Interfaces:**
- Consumes: transcript JSON format `{"lines": [{"start": float, "end": float, "text": str}, ...]}` (vodfinder.load_transcript), session `overlay_chunk_offset` (seconds to subtract from VOD times).
- Produces:
  - `wrap_caption(text: str, max_chars: int = 28) -> str` — greedy word wrap, ≤2 lines (truncate with ellipsis beyond).
  - `caption_windows_from_transcript(lines: list[dict], chunk_offset: float, duration: float) -> list[tuple[float,float,str]]` — maps each line to `(start-offset, end-offset, text)`, clamps to `[0, duration]`, drops lines fully outside; merges adjacent lines shorter than 1.0s into a common window when texts fit 2 lines combined (optional simplification: no merging, one drawtext per line — fine for ≤2 min clips).
  - `transcribe_to_windows(wav_path: str, duration: float, progress=None) -> list[tuple[float,float,str]]` — lazy-imports `faster_whisper`; loads model `small` with `compute_type="int8"` cached in `models/faster-whisper-small` (download_dir param), transcribes with `vad_filter=True`, returns `[(start, end, text)]` clamped like above.
  - `ensure_caption_audio(input_path: str) -> str` — returns `downloads/vad_16k_mono.wav` if it exists and is newer than input, else extracts it (same ffmpeg cmd as `_silero_segments`).

- [ ] **Step 1: Write the failing test** in `tests/test_captions.py`:

```python
import clipapp as core

def test_wrap_caption_two_lines_max():
    assert core.wrap_caption("one two three") == "one two three"
    long = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu"
    w = core.wrap_caption(long)
    assert w.count("\n") == 1 and len(max(w.split("\n"), key=len)) <= 28

def test_caption_windows_offset_and_clamp():
    lines = [
        {"start": 40.0, "end": 42.0, "text": "in moment"},
        {"start": 0.0, "end": 3.0, "text": "before chunk"},
        {"start": 200.0, "end": 202.0, "text": "after"},
    ]
    w = core.caption_windows_from_transcript(lines, chunk_offset=45.0, duration=30.0)
    assert [x[2] for x in w] == ["in moment"]
    assert abs(w[0][0] - (-5.0)) < 0.01 or w[0][0] >= 0.0

def test_caption_windows_empty():
    assert core.caption_windows_from_transcript([], 45.0, 30.0) == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_captions.py -v`
Expected: FAIL with "no attribute 'wrap_caption'"

- [ ] **Step 3: Implement** the four functions. `transcribe_to_windows` adds `faster-whisper` import inside the function with a RuntimeError message telling the user to `uv add faster-whisper` if missing. Whisper word timestamps not needed; segment start/end suffices.

- [ ] **Step 4: Run tests**

Run: `uv run python -m pytest tests/test_captions.py -v`
Expected: PASS

### Task 7: Post FX render + server API

**Files:**
- Modify: `clipapp.py` — `render_captioned_vertical(input_path, settings, segments, captions: list[tuple[float,float,str]] | None, title: str) -> str`
- Modify: `server.py` — new endpoints + worker branch

**Interfaces:**
- Consumes: `_filter_9_16(...)` output string, `build_overlay_chain`, `resolve_font`, `ensure_caption_audio`, `transcribe_to_windows`, `caption_windows_from_transcript`, `vodfinder.load_transcript`.
- Produces:
  - `render_captioned_vertical(...) -> str` path to `exports/vertical_9_16_captioned.mp4`. Builds the 9:16 filter (respecting `gameplay_only`), appends `,` + overlay chain to the final `[v]` branch as `...[vbase];[vbase]overlaychain[vout]` (drawtext chains directly: `filter[vbase]chain[vout]`), single x264 encode with same CRF/preset/audio as the main vertical.
  - `POST /api/postfx` body `{"title": str, "captions": bool}` → `_start_job("postfx", None, {"title": …, "captions": …})`; job resolves captions from `session["vod_transcript_lines"]` + `session["overlay_chunk_offset"]` when set (VOD flow), else transcribes via `transcribe_to_windows(ensure_caption_audio(raw))` when `captions=True` (progress message "Transcribing audio…" fraction 0.1→0.5, then "Rendering captioned clip…" 0.5→0.95). Emits `done` with `captioned: "/media/vertical_captioned.mp4?v=…"`.
  - `GET /api/fonts` → `{"fonts": [{"name": "Dortmund-ExtraBold", "path": "C:\\...\\Dortmund-ExtraBold.otf"}, ...]}` — enumerate both font dirs (.ttf/.otf), dedupe by stem, sorted by name.
  - `/media/vertical_captioned.mp4` route serving `exports/vertical_9_16_captioned.mp4`.
  - In `_do_vod_select`: store `session["vod_transcript_lines"] = (vodfinder.load_transcript(video_id) or {}).get("lines", [])` and `session["overlay_chunk_offset"] = chunk_start`; in `_do_process` (direct URL flow) set `session["vod_transcript_lines"] = None` and `session["overlay_chunk_offset"] = 0.0`.

- [ ] **Step 1: Write the failing test** in `tests/test_postfx_api.py` using FastAPI TestClient (httpx already a FastAPI dep):

```python
import server as srv
from fastapi.testclient import TestClient
client = TestClient(srv.app)

def test_fonts_endpoint_shape():
    r = client.get("/api/fonts")
    assert r.status_code == 200
    fonts = r.json()["fonts"]
    assert isinstance(fonts, list) and len(fonts) > 0
    assert all(set(f) == {"name", "path"} for f in fonts)
    names = [f["name"] for f in fonts]
    assert any("Dortmund" in n for n in names) or any("Impact" in n for n in names)

def test_postfx_requires_clip():
    r = client.post("/api/postfx", json={"title": "X", "captions": False})
    # 400 when no clip downloaded, 200 with job_id otherwise — both acceptable,
    # must not 404/500
    assert r.status_code in (200, 400)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_postfx_api.py -v`
Expected: FAIL — 404 on /api/fonts (route missing).

- [ ] **Step 3: Implement** `render_captioned_vertical` in clipapp.py + the three endpoints and worker branch in server.py per Interfaces. The postfx worker branch runs under the existing `_pipeline_lock` in `_worker`.

- [ ] **Step 4: Run tests**

Run: `uv run python -m pytest tests/ -v`
Expected: all PASS

- [ ] **Step 5: End-to-end smoke** — with the current downloaded clip: `uv run python -c "import clipapp as core; s=core.load_settings(); s['overlay_title']='Test Title'; p=core.render_captioned_vertical('downloads/input_clip.mp4', s, None, [(2.2,4.0,'hello caption')], 'Test Title'); print(p)"` then read `exports/vertical_9_16_captioned.mp4` duration via ffprobe (must be ~144s) and extract a frame at t=1.0 (title visible) and t=3.0 (caption visible) to `downloads/_diag/` and view both with the read tool.

### Task 8: Chat-clip post-render check

**Files:**
- Modify: `clipapp.py` — `check_vertical_chat_clip(vertical_path: str, chat_src_crop: str, frame_w: int, frame_h: int) -> str | None`
- Modify: `server.py` — `_do_process`/`_do_rerender` append warning to `status`

**Interfaces:**
- Produces: `check_vertical_chat_clip(...) -> str | None` — returns a warning string ("Chat may be clipped at the top of the vertical — adjust the chat crop and Re-Render.") or None. Implementation: map chat_crop's h fraction of frame_h to the vertical's scaled top-panel height; extract frames at t=0.5s and t=duration/2 via ffmpeg at 1080 wide; bright pixels (>200 luma) in the top 6 rows or bottom 6 rows of the top 480px band ⇒ warning. Skipped silently when `chat_check_enabled` is False or the vertical doesn't exist. Server: `warning = core.check_vertical_chat_clip(v, _settings["chat_crop"], *core.probe_video_dims(_session["raw_file"]))` after successful render; `status += (" " + warning) if warning else ""`.

- [ ] **Step 1: Write the failing test** in `tests/test_chat_check.py`:

```python
import clipapp as core

def test_chat_check_missing_file_returns_none():
    assert core.check_vertical_chat_clip("nope.mp4", "420:480:0:600", 1920, 1080) is None

def test_chat_check_disabled():
    import tempfile, os
    from PIL import Image
    p = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
    p.close()
    Image.new("RGB", (1080, 1920), (255, 0, 0)).save(p.name)  # not a real mp4; ffmpeg fails
    # disabled -> None even though file is garbage
    import server  # noqa: F401  (settings live in core.DEFAULT_SETTINGS)
    core.DEFAULT_SETTINGS["chat_check_enabled"] = False
    try:
        assert core.check_vertical_chat_clip(p.name, "420:480:0:600", 1920, 1080) is None
    finally:
        os.unlink(p.name)
        core.DEFAULT_SETTINGS["chat_check_enabled"] = True
```

Note: the function reads `chat_check_enabled` from `load_settings()` merged with `DEFAULT_SETTINGS`; the test toggles the default. The bright-edge case is exercised by the end-to-end render in Task 9 rather than a unit test (needs a real encoded vertical).

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_chat_check.py -v`
Expected: FAIL with "no attribute 'check_vertical_chat_clip'"

- [ ] **Step 3: Implement** per Interfaces in clipapp.py, wire the status append in server.py's `_do_process` and `_do_rerender`.

- [ ] **Step 4: Run tests**

Run: `uv run python -m pytest tests/ -v`
Expected: all PASS

### Task 9: Frontend — gameplay_only toggle, Post FX tab, fonts

**Files:**
- Create: `frontend/src/lib/PostFx.svelte`
- Modify: `frontend/src/App.svelte` (nav + third view; pass `settings` and SSE `captioned` URL), `frontend/src/lib/api.js` (`getFonts`, `postPostFx`), `frontend/src/lib/SettingsPanel.svelte` (gameplay_only checkbox)
- Build: `cd frontend && npm run build`

**Interfaces:**
- Consumes: `GET /api/fonts`, `POST /api/postfx`, SSE `done` payload key `captioned` (string URL or absent), settings key `gameplay_only` via existing `POST /api/settings`.
- Produces: Post FX view — title text input, font `<select>` (from /api/fonts, default = entry containing "Dortmund" else first), caption toggle ("Include captions (speech-to-text)"), Generate button (disabled while busy or no clip), progress bar reusing the App-level SSE `progress` events, and a `<video>` player bound to the `captioned` URL when present. `overlay_title`/`overlay_font`/`captions_enabled` are saved via the normal settings flow on Generate.

- [ ] **Step 1: Add API helpers** in `api.js` following the existing fetch pattern in that file (exact shape matches neighboring functions):

```js
export async function getFonts() { ... }        // GET /api/fonts -> fonts[]
export async function postPostFx(title, font, captions) { ... } // POST /api/postfx
```

- [ ] **Step 2: Add `gameplay_only` checkbox** to SettingsPanel.svelte — copy the exact markup/binding pattern of an existing boolean toggle in that file (label "Gameplay only — drop the chat panel"); saving flows through the existing `on:save` → `POST /api/settings`.

- [ ] **Step 3: Create PostFx.svelte** — panel styling copied from SettingsPanel.svelte (same CSS variable use: `--panel`, `--border`, `--muted`, `--accent-2`); props `settings`, `busy`, `captionedUrl`, `disabled`; dispatches `generate` with `{title, font, captions}`; local state for fonts list (fetch on mount via api.getFonts).

- [ ] **Step 4: Wire the view** in App.svelte — nav button "Post FX" (`view === 'postfx'`), render `<PostFx>` in that branch, route its `generate` event: save settings (`overlay_title`, `overlay_font`, `captions_enabled`) then call `postPostFx`, run the existing SSE job loop (same code path as rerender), and store the done-payload's `captioned` into a new `captioned` variable passed down as `captionedUrl`.

- [ ] **Step 5: Build and verify**

Run: `cd frontend && npm run build`
Expected: build succeeds with no errors. Then `uv run python -u server.py` and open http://127.0.0.1:7860 — check: Post FX tab lists Dortmund font, Generate runs a job, and the gameplay_only toggle appears in settings.

### Task 10: Dependency + docs + final pass

**Files:**
- Modify: `pyproject.toml` (add `faster-whisper`), `README.md`

- [ ] **Step 1:** `uv add faster-whisper` (or edit pyproject + `uv sync`).
- [ ] **Step 2:** README updates: "What it does" gains gameplay-only + Post FX bullets; Settings table gains the 9 new keys; a "Post FX (titles & captions)" section documenting the tab, the model download (~475MB one-time, cached in `models/faster-whisper-small`), and that captions on direct-URL clips trigger transcription (~30–60s).
- [ ] **Step 3:** Full test suite + smoke:

Run: `uv run python -m pytest tests/ -v && cd frontend && npm run build`
Expected: all green, build clean.

- [ ] **Step 4:** Manual end-to-end: process any short Twitch clip with gameplay_only on → verify vertical has no chat band; then Post FX with title only → captioned file shows title at seam; then title+captions on a VOD-finder clip → rolling captions timed to speech.
