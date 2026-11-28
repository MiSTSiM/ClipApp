# ClipApp

Local Twitch clip screening & reframing pipeline. Downloads a clip, optionally
trims silence (Silero VAD via ONNX Runtime, CPU) or by dB floor (ffmpeg
`silencedetect`), and exports a cleaned 16:9 horizontal cut plus a 9:16 vertical
(1080×1920) reframed for short-form: chat crop on top, center-zoomed gameplay on
the bottom. Settings adjustable in plain English via a local Ollama model.

The UI is a **Svelte 4** single-page app served by a small **FastAPI** backend;
the pipeline itself lives in `clipapp.py`.

**Target:** Windows 10 22H2+ / Windows 11, NVIDIA RTX 3060 Ti (8 GB), recent
NVIDIA Game Ready driver. No Administrator required for any step.

---

## Quick start (two double-clicks)

Easiest path — from Explorer, in this order:

1. Double-click **`setup.bat`** → installs everything (idempotent; safe to re-run). When it finishes, **close that window and open a fresh terminal** so PATH updates take effect.
2. Double-click **`run.bat`** → starts the app at <http://127.0.0.1:7860>.

The `.bat` files just invoke the `.ps1` scripts with `-ExecutionPolicy ByPass`,
so you don't have to fight Windows' default script-execution policy. If you
prefer the terminal:

```powershell
powershell -ExecutionPolicy ByPass -File .\setup.ps1
powershell -ExecutionPolicy ByPass -File .\run.ps1
```

`setup.ps1` handles every dependency below; `run.ps1` verifies them and
launches the app. Both are safe to re-run.

---

## What `setup.ps1` installs

| Component | How | Why |
|-----------|-----|-----|
| **winget** (App Installer) | bundled on Win10 22H2+ / Win11 | the package manager for everything else |
| **uv** | `winget install --id astral-sh.uv -e` | Python env + dependency manager (no separate Python install needed) |
| **yt-dlp** | `winget install --id yt-dlp.yt-dlp -e` | Twitch clip downloader; pulls in **FFmpeg** and **Deno** as winget deps automatically |
| **FFmpeg** | comes with yt-dlp's winget package, or `winget install --id yt-dlp.FFmpeg -e` | download/merge/trim/export — the workhorse |
| **Deno** | comes with yt-dlp's winget package, or `winget install --id DenoLand.Deno -e` | JS runtime yt-dlp needs since v2025.11.12 |
| **Ollama** | `winget install --id Ollama.Ollama -e` | local LLM runtime; uses CUDA via your existing NVIDIA driver (no separate CUDA toolkit) |
| **qwen2.5:3b-instruct** | `ollama pull qwen2.5:3b-instruct` (~2 GB) | text model — parses plain-English settings to JSON |
| **Node.js LTS** | `winget install --id OpenJS.NodeJS.LTS -e` | builds the Svelte frontend (`frontend/`) |
| **Python deps** | `uv sync` (~150 MB venv) | fastapi, uvicorn, onnxruntime, numpy, pillow, openai, plyer |

The Silero VAD model (~4 MB ONNX, MIT) downloads automatically on first use of
speech mode and is cached in `models/silero_vad.onnx`. No `auto-editor` needed —
dB mode uses ffmpeg's built-in `silencedetect` filter.

### NVIDIA / CUDA notes

- Your **RTX 3060 Ti** (compute capability 8.6) is officially supported by Ollama.
- You need a **recent NVIDIA Game Ready driver** (551.61+). No separate CUDA
  toolkit install — Ollama's Windows build links against the display driver.
- Verify the GPU is actually being used by Ollama:
  ```powershell
  nvidia-smi    # confirm the card is visible
  ollama ps     # while a model is loaded, shows GPU vs CPU
  ```
  Single-digit tokens/sec means silent CPU fallback — update your driver.

---

## Running the app

```powershell
.\run.ps1
```

Opens <http://127.0.0.1:7860> in your browser automatically. On the first run
`run.ps1` also builds the Svelte UI (`frontend/dist`).

Manual launch (if you want to skip the launcher):
```powershell
uv run python -u server.py
```

Stop the app with **Ctrl+C** in the terminal running it. If it was started in
the background and no terminal is attached, stop the listener on port 7860:
```powershell
Get-NetTCPConnection -LocalPort 7860 -State Listen |
  ForEach-Object { Stop-Process -Id $_.OwningProcess }
```
Closing the browser tab only closes the UI; the Python server keeps running
until you stop it that way.

Browser auto-open is opt-in: `run.ps1` and `run.bat` never open a browser unless
`CLIPAPP_BROWSER=1` is set, so the native-window launcher stays the default.

Frontend development (hot reload, backend proxied on :7860):
```powershell
# terminal 1
uv run python -u server.py
# terminal 2
cd frontend
npm install
npm run dev        # http://127.0.0.1:5173
```

Rebuild the production UI after changing anything in `frontend/src`:
```powershell
cd frontend
npm run build
```

The first clip download triggers the VAD model download (~4 MB, one-time).

---

## What it does

1. **Download** — `yt-dlp` fetches the clip to `downloads/input_clip.mp4`.
2. **Layout detect** — samples a handful of timestamps and extracts the most
   visually active frame (avoids black fades/loading screens), then detects a
   solid chat/side panel on the left from its color boundary. The chat crop is
   widened to the full panel so line ends aren't clipped, and the gameplay crop
   is auto-centered on the remaining game region (so a 4:3 game shown on the
   right is framed correctly).
3. **Fine-tune the framing** — the output player and trim timeline span the full
   width of the window; the layout preview and settings sit below them. The
   preview is interactive: drag the yellow chat box or green gameplay box to
   move it, or drag a handle to resize. Changes save to `settings.json`; click
   **Re-Render** to apply them. The green box starts from the automatic best
   guess — dragging it stores an explicit `gameplay_crop`, and moving the
   zoom/left-edge sliders returns it to auto.
4. **Trim editor** — the timeline opens with one green keep-box per detected
   speech section and gray cut regions between them. Drag a box's edges to
   resize it, double-click a box to drop it, or click a gray region to add it
   back as a keep-box. Boxes are independent, so the clip is assembled from
   several kept regions and everything outside them is removed. Gold tabs at
   the top of the track set an overall start/end trim. "Auto" reverts to the
   detected sections; "Keep all" collapses to a single full-range box. Boxes
   are stored in `manual_segments` and override silence detection.
   Toggle **Cut** to fix a silence the detector missed: drag across a keep-box
   to remove that range (splitting it in two) or click once to remove a short
   0.2s slice. Cut ranges are written back to `manual_segments`, so they survive
   reloads and Re-Render. Toggle Cut off to drag box edges again.
   Box edges **snap to silence boundaries** (hold Shift while dragging to
   disable snapping), the timeline shows a loudness waveform under the boxes,
   and keyboard shortcuts work while the timeline has focus: `Space`
   play/pause, `←/→` nudge the selected edge 1s, `Shift+←/→` 0.1s.
5. **Trim** (default `speech` mode) — Silero VAD (ONNX, CPU) finds speech
   segments; segments are folded directly into the export `filter_complex` so
   there is exactly **one encode per output**, no lossy intermediate.
   `db` mode uses ffmpeg's built-in `silencedetect` filter via the same pipeline.
   **Dialing it in:** the *Sensitivity* slider and the *VAD threshold* are two
   views of the same number — move either and the other follows. **Auto-calibrate**
   samples the clip's audio and picks the threshold at the natural
   speech/silence split. The timeline's **Threshold** button opens the visual
   editor: a draggable line over the voice-activity curve with kept (green) /
   cut (grey) shading and a live preview that runs the *exact* detection math,
   a numeric input for exact values, `[` / `]` keys for 0.01 nudges, and
   **Apply** to commit (or drag the existing box edges — they snap to the
   preview boundaries). The faint green curve under the waveform always shows
   voice activity so you can see why boxes form.
   *Head/Tail pad* keep 0.16s/0.2s of breathing room around speech (fixes
   clipped first syllables), and *Merge gap* controls how close speech windows
   must be to stay in one box. **Speech detector** switches engines: Silero
   (fast default) or inaSpeechSegmenter (CNN, slower but different behavior on
   noisy/game audio) — use `uv run python scripts/vad_compare.py <clip.mp4>`
   to compare both engines on a real clip side by side.
6. **Export** —
   - `exports/horizontal_16_9.mp4` — stream-copied (`-c copy`) when no trimming
     is needed, otherwise re-encoded.
   - `exports/vertical_9_16.mp4` — 1080×1920: top 1080×480 chat panel
     (scaled to fill the width, anchored to the newest lines so older
     messages may be cropped — no black bars), bottom 1080×1440
     center-zoomed gameplay, stacked.
   - Both encodes run in parallel, and audio is loudness-normalized to
     -14 LUFS (`loudnorm`) so clips from different streams land at a
     consistent volume. The progress bar tracks the real encode position.
   - **Quality** (Settings): *Draft* renders a fast 720p-class review copy;
     switch back to *Standard* and Re-Render for the final.
   - **GPU encoding** (Settings): uses NVENC (`h264_nvenc`) when your NVIDIA
     GPU supports it — roughly 5–10× faster encodes. Falls back to CPU x264
     automatically when unavailable.
   - **Gameplay only** (Settings): drops the chat panel — the vertical output
     is gameplay filling the whole 1080×1920 frame.
   - **Recent clips** — the strip above the studio lists your last 12
     processed clips; click one to restore its source file and settings
     (available while the source file still exists on disk).

7. **Post** - the "Post" tab burns a title and rolling captions into a
   copy of the vertical (`exports/vertical_9_16_captioned.mp4`; the clean
   export stays untouched). The title shows at t=0 in the font you pick
   (Dortmund ExtraBold by default) and fades out after ~2s, positioned at the
   chat/gameplay seam — which stays put even in gameplay-only mode. Captions
   roll below the seam, timed to speech: VOD-finder clips use the cached
   transcript instantly; direct clip URLs run local speech-to-text
   (faster-whisper small, int8 CPU — ~475MB model download once, ~30–60s
   transcribe per clip). After every render a quick check samples the vertical
   and warns in the status line if chat text looks clipped at the panel edge.

   **Caption timing** — *Word-timed captions* (default) group speech into
   2–4 word phrases paced by real word timestamps (0.7s–4s each); uncheck it
   for full-line captions, which read better when several people talk over
   each other.

   **Styling** — title and captions each have a size, outline thickness,
   base color (hex picker) and background-plate toggle; wrapping is
   pixel-aware so larger fonts wrap into up to 3 lines instead of spilling
   off the frame. **Outro stitching**: check *Stitch outro* to crossfade your
   outro (default `outro_default/Clips Intro.mp4`) onto the vertical's tail —
   drop any video onto the drop-zone to override it for one render. Check
   *Also render 16:9* for a long-form variant where the same asset leads as
   an intro.

   **Outro & 16:9** — *Stitch outro onto shorts* crossfades
   `outro_default/Clips Intro.mp4` onto the vertical's end (the asset is
   pre-designed to center-crop to 1080×1920). *Also render 16:9* produces
   `exports/horizontal_16_9_captioned.mp4` with the same asset leading as an
   intro for long-form uploads. Both are off by default; the crossfade length
   is adjustable.

---

## VOD Finder

The **VOD finder** tab takes a YouTube VOD link and surfaces short-form moments
without downloading the whole video:

1. `yt-dlp` reads the title/duration and pulls the English caption track
   (`json3`, manual or auto-generated).
2. Rolling auto-caption duplicates are collapsed into clean transcript lines.
3. The transcript is split into overlapping 8-minute windows. The local Ollama
   model is asked for funny / surprising / self-contained moments, returning
   transcript **line ids** instead of timestamps.
4. Python maps those ids back to seconds, de-dupes picks across window
   boundaries, and ranks them.

Each candidate shows its time range, duration, title, reason, score, and the
full transcript for the moment plus the selected context, with the lines the
model picked highlighted and the surrounding context dimmed. There is no
"Show more" toggle — long moments scroll inside the card. **Edit this clip**
downloads the moment plus a configurable amount of context (default ±45s,
selectable from none to ±3 min), detects the layout, runs the normal silence
trim (Silero VAD) over the downloaded chunk, and loads it into the studio.
The speech inside the picked moment arrives as keep-boxes; the downloaded
context stays gray in the timeline so you can add it back with one click.
**Re-analyze** re-runs the model on the cached transcript without re-downloading
captions.

- Transcripts and results are cached in `cache/vod/<video_id>/`.
- Only English captions are supported for now.
- If YouTube demands a bot check:
  ```powershell
  $env:CLIP_COOKIES_FROM_BROWSER = "chrome"   # or edge / firefox
  ```
- The default `qwen2.5:3b-instruct` finds obvious moments. For better comedic
  judgment on the 8 GB RTX 3060 Ti, pull and use a 7–8B Q4 model:
  ```powershell
  ollama pull qwen2.5:7b-instruct
  $env:CLIP_FINDER_MODEL = "qwen2.5:7b-instruct"
  ```

---

## Settings

Plain-English via the chat box, or edit `settings.json` directly (created on
first run, persisted across restarts):

| key                  | meaning                                              |
|----------------------|------------------------------------------------------|
| `silence_mode`       | `speech` (Silero VAD) or `db` (ffmpeg silencedetect) |
| `threshold`          | dB floor for `db` mode, e.g. `-15dB`                 |
| `silence_margin`     | lead-in/out, e.g. `0.6s` or `0.2s,0.6s`              |
| `vad_threshold`      | Silero speech-probability threshold (0.1–0.9)        |
| `vad_min_silence_ms` | min silence (ms) to split speech segments            |
| `db_min_silence_s`   | min silence (seconds) to cut in `db` mode            |
| `chat_crop`          | `w:h:x:y` on the source frame (top-left is 0,0)      |
| `gameplay_zoom`      | auto-mode zoom factor for the gameplay panel (1.0–2.0) |
| `gameplay_x0`        | auto-mode left edge of the gameplay area, 0–1 of width (0 = full frame; ~0.24 = chat panel on the left, game on the right) |
| `gameplay_crop`      | explicit `w:h:x:y` gameplay crop set by dragging the preview; empty = auto |
| `video_start`        | trim: keep from this second (0 = beginning) |
| `video_end`          | trim: keep up to this second (0 = end of clip) |
| `manual_segments`    | `null` = auto silence trim; else list of `[start,end]` kept regions from the trim editor |
| `gameplay_only`      | `true` = vertical output is gameplay filling 1080×1920, no chat panel |
| `loudnorm_enabled`   | loudness-normalize both outputs to -14 LUFS (default on) |
| `overlay_title`      | title text burned in by Post FX (set in the Post FX tab) |
| `overlay_font`       | path of the title/caption font file (empty = Dortmund ExtraBold, then Impact) |
| `overlay_fontsize_title` | title size in px (default 56) |
| `overlay_fontsize_caption` | caption size in px (default 34) |
| `captions_enabled`   | Post FX: include rolling captions from speech |
| `chat_check_enabled` | warn when chat text looks clipped in the rendered vertical (default on) |

Override the text model or Ollama URL without editing code:
```powershell
$env:CLIP_TEXT_MODEL = "qwen2.5:7b-instruct"   # larger text model
$env:OLLAMA_BASE_URL = "http://127.0.0.1:11434/v1"
.\run.ps1
```

---

## Caching

Re-running the same URL skips the download. Re-rendering with only crop/zoom
changed skips re-trimming. Re-rendering with nothing meaningful changed skips
re-encoding entirely.

---

## Project layout

```
ClipApp/
├── clipapp.py        # pipeline core (download, detect, trim, export)
├── vodfinder.py      # VOD captions -> transcript windows -> LLM moments
├── server.py         # FastAPI backend + SSE progress + media/API routes
├── setup.ps1         # one-time installer (idempotent)
├── setup.bat         # double-click wrapper for setup.ps1
├── run.ps1           # launcher (verifies prereqs, builds UI, starts app)
├── run.bat           # double-click wrapper for run.ps1
├── frontend/         # Svelte 4 + Vite UI
│   ├── src/App.svelte
│   ├── src/lib/      # MediaPanel, SettingsPanel, ChatPanel, VodFinder, api.js
│   └── dist/         # production build served by FastAPI (gitignored)
├── pyproject.toml    # Python deps
├── uv.lock           # exact dep versions for reproducible installs
├── README.md         # this file
├── .gitignore
├── .venv/            # created by `uv sync` (gitignored)
├── downloads/        # raw + intermediate clips (gitignored)
├── exports/          # final 16:9 and 9:16 outputs (gitignored)
├── cache/vod/        # transcripts + candidate lists per VOD (gitignored)
├── models/           # cached silero_vad.onnx + faster-whisper-small (gitignored)
└── settings.json     # persisted user settings (gitignored)
```

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `uv` / `yt-dlp` / `ollama` "not recognized" right after `setup.ps1` | Open a **new** terminal. winget's PATH updates only reach new sessions. |
| Ollama API not responding on port 11434 | Run `.\run.ps1` (it starts the service), or: `Start-Process ollama serve` |
| Ollama running on CPU instead of GPU | Update your NVIDIA driver to 551.61+. Verify with `ollama ps` while a model is loaded. |
| yt-dlp stuck at 360p | FFmpeg missing. Run `winget install --id yt-dlp.FFmpeg -e`, reopen terminal. |
| Port 7860 already in use | Close the previous app instance, or change the port in `server.py` (and `frontend/vite.config.js`). |
| "Frontend not built" (HTTP 503) | Run `cd frontend; npm install; npm run build`, or re-run `.\run.ps1`. |
| "silero_vad is not installed" (legacy error) | You're on an old version. Current code uses onnxruntime, not silero-vad. Run `uv sync`. |

---

## Social uploads (Post tab)

After rendering, the **Post** tab can upload the vertical straight to YouTube and TikTok.

**YouTube (official Data API v3, free):**
1. In [Google Cloud Console](https://console.cloud.google.com/), create a project → **OAuth client ID** → type **Desktop app** → download the JSON.
2. Save it as `config/client_secret.json` in the app folder.
3. In the Post tab click **Connect YouTube** — a browser window opens for the Google sign-in; the token is stored locally (`config/token.json`) and refreshed automatically.
4. ~6 uploads/day on the free 10,000-unit quota (each upload costs 1,600 units); request a quota increase if you ever need more.
5. The channel is chosen during sign-in if your Google account has several (one token at a time; reconnect to switch channels).

**TikTok (unofficial browser automation):**
1. Log into [tiktok.com](https://tiktok.com) in Chrome.
2. Open DevTools (F12) → **Application** → **Cookies** → `https://www.tiktok.com` → copy the value of the `sessionid` cookie.
3. Paste it into Post → TikTok → **Save**.

The uploader drives a real (headless) browser with your session, so it posts exactly like you would. Caveats: it's unofficial — a TikTok UI change can break it until the `tiktok-uploader` library updates; and the sessionid expires every few weeks (paste a fresh one when uploads start failing with auth errors).

**Title / description / tags:** one shared set applies to every platform, and the description comes pre-filled with your saved default template (edit it in the Post tab and click **Save description as default**). YouTube gets the tags as video tags; TikTok gets them appended as `#hashtags`. Enable the per-platform overrides to customize YouTube's title or TikTok's description independently. Limits are enforced with a clear error (YouTube title ≤100 chars, TikTok description ≤2200). Suggested-tag chips (from the transcript's key terms) appear after a captioned render — click to add.

**Privacy:** YouTube uploads support public, unlisted or private.

**Instagram / X:** planned later — IG needs the account converted to a Creator/Business account; X's API is pay-per-use.

---

## Updating

```powershell
winget upgrade --id yt-dlp.yt-dlp -e     # yt-dlp changes often; keep current
winget upgrade --id Ollama.Ollama -e
uv sync                                   # picks up any new Python dep versions
```
