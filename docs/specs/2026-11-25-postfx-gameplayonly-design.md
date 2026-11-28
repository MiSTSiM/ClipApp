# Post-FX stage, gameplay-only mode, parallel encodes — design

Date: 2026-11-25
Status: approved scope, awaiting plan

## Intent

Three user asks, plus the three performance features agreed earlier this session:

1. **Batch 1 (performance/quality):** post-render chat-clipped check, 2–3 frame layout voting, loudness normalization.
2. **Gameplay-only mode:** a toggle that drops the chat panel; the vertical output is gameplay filling all 1080×1920.
3. **Title + rolling captions overlay:** manual title (font selectable, default Dortmund ExtraBold) at the chat/gameplay seam from t=0, fading out ~2s in; rolling captions (from transcript) in smaller text at the same seam position afterwards. In gameplay-only mode the overlay stays at y=480 (the seam's position as if the chat panel existed). This is a **separate post-processing stage** with its own UI tab, applied after crop/timing are settled, because local speech-to-text costs ~30–60s per clip.

## Goals / non-goals

Goals:
- New "Post FX" tab in the UI: title text input, font selector, caption toggle, Generate button; progress via the existing SSE job stream.
- Gameplay-only toggle lives in the studio (LayoutPanel/SettingsPanel), affects the 9:16 export only.
- Captions: rolling (current spoken line always visible at the seam), timed from VOD transcripts when present; direct-URL clips get local Whisper transcription on demand in the Post FX stage (not in the main pipeline).
- Overlay via ffmpeg `drawtext` + `enable/alpha` expressions in the same single encode as the vertical (no extra pass when only the title is used; captions require one transcribe pass).
- Efficiency: run the 16:9 and 9:16 encodes concurrently (two ffmpeg processes); in gameplay-only mode the 9:16 filter skips the chat branch.
- Post-render chat check: sample 2 frames from the vertical, warn in the status line if bright text touches the crop edges.

Non-goals (this round):
- No per-stream layout profiles, no export presets, no moment re-scoring (parked).
- No caption styling beyond font/size/color defaults in settings.json.
- 16:9 output never gets overlays (it's the raw cut).

## Approaches (considered / chosen)

- **Overlay in main pipeline vs separate stage:** chosen *separate stage* — user decision, because Whisper transcription is too slow to sit in the main path, and title tweaks shouldn't re-trim/re-encode from scratch... except they do re-encode the vertical; accepted trade-off (the vertical encode is ~20–40s).
- **Whisper implementation:** `faster-whisper` (CTranslate2, CPU int8, small model ~475MB download once, cached in `models/`). Chosen over openai-whisper (slower) and whisper.cpp (extra build step on Windows).
- **Parallel encodes:** thread pool with 2 ffmpeg subprocesses; both read the same input file, no shared mutable state. Straightforward, no extra deps.
- **Font discovery:** enumerate `C:\Windows\Fonts` + `%LOCALAPPDATA%\Microsoft\Windows\Fonts` (.ttf/.otf), let the user pick; default Dortmund-ExtraBold.otf if installed, else Impact. drawtext needs `fontfile=` path — escape colons on Windows (`C\:/...`).

## Behavior details

- **Gameplay-only:** new setting `gameplay_only` (bool, default false). `_filter_9_16` branches: crop gameplay region → scale to fill 1080×1920 (force_original_aspect_ratio=increase + center crop) → setsar. No vstack. Gameplay crop resolution: same resolve_gameplay_crop as today.
- **Overlay timing:** title alpha = visible 0→1.8s, fade to 0 by 2.2s. Captions: first caption fades in at 2.2s, each caption line shows during its transcript window (rolling: next line replaces it). Seam y=480; title fontsize ~56, captions ~34 (settings: `overlay_fontsize_title`, `overlay_fontsize_caption`).
- **Caption text:** wrap at ~28 chars/line, 2 lines max, centered; white text, black box @ 0.55 alpha, box border 6px.
- **Transcript mapping:** VOD clips — captions JSON already cached per video; chunk offset (`chunk_start`) known at select time, stored in session; map line windows into chunk time. Direct clips — transcribe `downloads/input_clip.mp4` audio (16k mono wav already produced by VAD prep when speech mode ran; otherwise make it).
- **Output:** Post FX writes `exports/vertical_9_16_captioned.mp4` (keeps the uncaptioned one intact). UI shows both players; "captioned" replaces vertical when generated.
- **Chat-clipped check:** after any 9:16 render, extract 2 frames (t=0.5s, midpoint), check top 8 rows / bottom 8 rows of the chat region for bright pixels (>200 luma); if found, append warning to status. Warn-only.
- **Layout voting:** extract_preview_frame already returns best frame; extend to score top-3 corner-chat frames, run _corner_chat_box on each, take the widest box (most conservative). Cost ~+1s.
- **Loudnorm:** add `loudnorm=I=-14:TP=-1.5:LRA=11` to both outputs' audio chains when `loudnorm_enabled` (default true).
- **Parallel encodes:** export_videos spawns both encodes concurrently via threads; progress reported as min of the two.

## Settings added

`gameplay_only` (false), `overlay_title` (""), `overlay_font` (path, default Dortmund), `overlay_fontsize_title` (56), `overlay_fontsize_caption` (34), `captions_enabled` (false per clip), `loudnorm_enabled` (true), `chat_check_enabled` (true).

## What's left to the builder

- faster-whisper dependency pin + model cache location (`models/faster-whisper-small`).
- drawtext string escaping (Windows paths, apostrophes in titles).
- Font list endpoint `GET /api/fonts`.
- Post FX API: `POST /api/postfx` (job: transcribe if needed + render captioned vertical), SSE progress reuse.
- Tests: filter-string builders for gameplay-only and overlay cases (pure functions), caption window mapping.
