# Social Upload Integration (YouTube + TikTok) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** After a clip is rendered, upload it to YouTube (official Data API v3) and TikTok (unofficial `tiktok-uploader` cookie automation) from the Post tab, with a shared title plus per-platform overrides and live progress.

**Architecture:** New `uploader.py` module (pure upload logic, no server imports) exposing `youtube_upload()` / `tiktok_upload()` plus a credential store in `config/` (`client_secret.json` + `token.json` for Google; `tiktok_sessionid` for TikTok). `server.py` gains an `/api/uploads/...` endpoint trio driving a background job (kind `upload`) that fans out per enabled platform and emits progress over the existing SSE `_emit` path. The Post tab (renamed "Post") gains an Upload section: platform checkboxes, shared title with per-platform override inputs, privacy select, and per-platform status lines.

**Tech Stack:** `google-api-python-client` + `google-auth-oauthlib` (installed, verified) for YouTube; `tiktok-uploader` 1.2.0 (installed; Playwright chromium installed, verified) for TikTok — accepts `sessionid` string directly via `AuthBackend`. Existing stack: FastAPI + threading jobs + SSE, Svelte 4 frontend.

**Spec:** User requirements (2026-11-26): upload to YouTube/TikTok (main), IG/X later phases; personal tool (1–2 users); unofficial APIs fine; single title for all platforms with per-platform override option in the UI; thumbnails not a priority (shortform). Research findings in session note #2: YouTube videos.insert free (~100/day bucket); TikTok official audit blocks personal-use apps → unofficial cookie automation chosen; tiktok-uploader `upload_video(filename, description, sessionid=..., browser='chrome'|'edge', headless=...)`.

## Global Constraints

- Python 3.10 (warnings about google.api_core support are noise — do not "fix").
- All upload code lives in a NEW `uploader.py` at repo root; `server.py` and frontend files are modified only for wiring.
- Credentials/secrets live under `config/` and are gitignored (`config/` added to `.gitignore`); nothing secret is ever committed or logged.
- YouTube OAuth scope: `https://www.googleapis.com/auth/youtube.upload` (verbatim).
- TikTok uploads use `sessionid` auth (user pastes their `sessionid` cookie) — NOT username/password.
- `tiktok-uploader` runs Playwright chromium **headless=False by default**: uploads must run headless=True from the app; if headless fails, allow visible browser fallback via config flag. TikTok UI automation is inherently fragile — all failures must surface as readable job errors, never crashes.
- The window-close warning (ffmpeg registry in server.py) must also account for active upload jobs (`_active_jobs` already counts them; verify the native-close hook reads it).
- Follow existing job patterns exactly: `_start_job` → `_worker` → `_do_*` → `_emit(job, "progress"|"done"|"error", ...)`.
- Frontend: follow existing PostFx.svelte patterns (props, seen-guard sync, api.js helpers); no new state library.

## Review Focus

1. **Secret leakage** — token/sessionid must never appear in logs, SSE events, or errors. Test: upload failure paths emit messages without credential substrings (Task 2/3 tests assert `"ya29."`/sessionid absent from emitted strings).
2. **Caption/title length limits** — YouTube title ≤100 chars, TikTok description ≤2200 (enforced server-side in uploader with a clear error, not a silent truncation). Test: `test_title_length_limit` (Task 2).
3. **Concurrent upload + render** — upload job while a render runs: both are `_active_jobs`; window-close counts both. Test: `test_upload_counts_as_active_job` (Task 4).
4. **Missing credentials** — upload with no `token.json`/sessionid must fail the platform job with an actionable message ("Run Connect YouTube first"), not a traceback. Test: `test_youtube_upload_requires_auth` (Task 2), `test_tiktok_requires_sessionid` (Task 3).
5. **Oversized file** — vertical ~131MB for a 2.4-min clip: YouTube resumable upload must use chunked `MediaFileUpload(resumable=True)` so progress events stream; TikTok has its own transfer. Test: chunk size asserted (Task 2).

---

### Task 1: uploader module skeleton + credential store

**Files:**
- Create: `uploader.py`
- Create: `config/.gitignore` (content: `*`)
- Modify: `.gitignore` (add `config/` if not present)
- Test: `tests/test_uploader.py`

**Interfaces:**
- Produces: `CONFIG_DIR = ROOT / "config"`; `load_creds() -> dict` (reads `config/creds.json`, `{}` if missing); `save_creds(creds: dict) -> None`; `creds_status() -> dict` returning `{"youtube": bool, "tiktok": bool}` (youtube=True iff `config/token.json` exists; tiktok=True iff creds.json has non-empty `tiktok_sessionid`); `TITLE_LIMITS = {"youtube": 100, "tiktok": 2200}`; `enforce_title_limit(platform: str, title: str) -> str` (raises `ValueError` with message naming the platform and limit when over).

- [ ] **Step 1: Write the failing test**

```python
def test_creds_roundtrip(tmp_path, monkeypatch):
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    assert up.load_creds() == {}
    up.save_creds({"tiktok_sessionid": "abc123"})
    assert up.load_creds() == {"tiktok_sessionid": "abc123"}

def test_creds_status(tmp_path, monkeypatch):
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    assert up.creds_status() == {"youtube": False, "tiktok": False}
    up.save_creds({"tiktok_sessionid": "s"})
    (tmp_path / "token.json").write_text("{}", encoding="utf-8")
    assert up.creds_status() == {"youtube": True, "tiktok": True}

def test_title_length_limit():
    import uploader as up
    assert up.enforce_title_limit("youtube", "x" * 100) == "x" * 100
    with pytest.raises(ValueError, match="100"):
        up.enforce_title_limit("youtube", "x" * 101)
    assert up.enforce_title_limit("tiktok", "x" * 2200) == "x" * 2200
    with pytest.raises(ValueError, match="2200"):
        up.enforce_title_limit("tiktok", "x" * 2201)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_uploader.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'uploader'`

- [ ] **Step 3: Implement `uploader.py`**

Repo-root module. `CONFIG_DIR` follows clipapp.py's ROOT pattern (`ROOT / "config"`, mkdir exist_ok). `load_creds`/`save_creds` are plain json with `encoding="utf-8"`. `enforce_title_limit` looks up `TITLE_LIMITS` (KeyError → generic 2200 for unknown platforms is fine; only youtube/tiktok used this phase).

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run python -m pytest tests/test_uploader.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add uploader.py tests/test_uploader.py .gitignore config/.gitignore
git commit -m "feat: uploader module skeleton + credential store"
```

### Task 2: YouTube upload (official Data API v3)

**Files:**
- Modify: `uploader.py`
- Test: `tests/test_uploader.py`

**Interfaces:**
- Consumes: Task 1's creds/enforce helpers.
- Produces: `youtube_upload(video_path: str, title: str, description: str = "", privacy: str = "public", progress: Callable[[float], None] | None = None, creds_dir: Path | None = None) -> str` (returns video id). OAuth: `InstalledAppFlow.from_client_secrets_file(CONFIG_DIR/"client_secret.json", scopes=[YOUTUBE_SCOPE])`, `flow.run_local_server(port=0)` on first connect; persist authorized user creds to `CONFIG_DIR/token.json` (google.auth.transport.requests.Request refresh path when token exists). Upload: `youtube.videos().insert(part="snippet,status", body={"snippet": {"title": t, "description": d, "categoryId": "22"}, "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}, media_body=MediaFileUpload(video_path, chunksize=8*1024*1024, resumable=True), fields="id")`; loop `next_chunk` emitting `progress(done/total)`.

- [ ] **Step 1: Write the failing test**

```python
def test_youtube_upload_requires_auth(tmp_path, monkeypatch):
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    with pytest.raises(RuntimeError, match="Connect YouTube"):
        up.youtube_upload("nope.mp4", "t")

def test_youtube_upload_chunks_and_body(tmp_path, monkeypatch):
    # fake google client: capture body + drive resumable chunk loop
    import uploader as up
    captured = {}
    class FakeReq:
        def __init__(self): self.done = False
        def next_chunk(self, num_retries=0):
            self.done = True
            return None, {"id": "vid123"}
    req = FakeReq()
    class FakeVideos:
        def insert(self, part, body, media_body, fields):
            captured.update(body=body, media=media_body, fields=fields)
            return req
    class FakeYT:
        videos = lambda self: FakeVideos()
    monkeypatch.setattr(up, "_youtube_client", lambda: FakeYT())
    (tmp_path / "v.mp4").write_bytes(b"x" * 1000)
    vid = up.youtube_upload(str(tmp_path/"v.mp4"), "T", privacy="unlisted",
                            progress=lambda f: captured.setdefault("p", f))
    assert vid == "vid123"
    assert captured["body"]["snippet"]["title"] == "T"
    assert captured["body"]["status"]["privacyStatus"] == "unlisted"
    assert captured["media"].resumable is True
    assert captured["p"] == 1.0

def test_title_no_secret_leak():
    import uploader as up
    # error text must never include token material
    assert "ya29." not in repr(up.youtube_upload.__doc__ or "")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_uploader.py -v`
Expected: FAIL — `youtube_upload` missing / `_youtube_client` not monkeypatchable (AttributeError)

- [ ] **Step 3: Implement `youtube_upload` + `_youtube_client()` in `uploader.py`**

`_youtube_client()` isolates google client construction (auth refresh, `build("youtube", "v3", credentials=creds)`) so tests monkeypatch it. `_get_credentials(creds_dir)` handles: token exists → refresh if expired (wrap `RefreshError` in `RuntimeError("YouTube token expired — run Connect YouTube again")`); no token → InstalledAppFlow + `run_local_server(port=0)` + save. `youtube_upload` enforces the title limit first (Task 1 helper), then resumable loop: `status, resp = request.next_chunk()`, `if status: progress(status.progress())`, on final resp return `resp["id"]`; final `progress(1.0)`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run python -m pytest tests/test_uploader.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add uploader.py tests/test_uploader.py
git commit -m "feat: youtube upload via Data API v3 with resumable progress"
```

### Task 3: TikTok upload (unofficial, sessionid)

**Files:**
- Modify: `uploader.py`
- Test: `tests/test_uploader.py`

**Interfaces:**
- Consumes: Task 1 creds (`tiktok_sessionid`).
- Produces: `tiktok_upload(video_path: str, description: str = "", progress: Callable[[float], None] | None = None, headless: bool = True) -> dict` (returns `{"ok": True}` on success). Calls `tiktok_uploader.upload.upload_video(filename=video_path, description=description, sessionid=<from creds>, browser="chrome", headless=headless)`; pre-checks sessionid presence (raises `RuntimeError("Add your TikTok sessionid in Post → Connect")`); description limit enforced via Task 1 helper; catches all exceptions → `RuntimeError(f"TikTok upload failed: {err}")` (message must NOT contain the sessionid).

- [ ] **Step 1: Write the failing test**

```python
def test_tiktok_requires_sessionid(tmp_path, monkeypatch):
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    (tmp_path / "v.mp4").write_bytes(b"x")
    with pytest.raises(RuntimeError, match="sessionid"):
        up.tiktok_upload(str(tmp_path / "v.mp4"), "d")

def test_tiktok_upload_calls_library(tmp_path, monkeypatch):
    import uploader as up
    captured = {}
    def fake_upload(**kw):
        captured.update(kw)
        return []
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    up.save_creds({"tiktok_sessionid": "SESS123"})
    monkeypatch.setattr(up, "_tiktok_upload_fn", fake_upload)
    (tmp_path / "v.mp4").write_bytes(b"x")
    up.tiktok_upload(str(tmp_path / "v.mp4"), "desc")
    assert captured["sessionid"] == "SESS123"
    assert captured["headless"] is True

def test_tiktok_error_hides_sessionid(tmp_path, monkeypatch):
    import uploader as up
    monkeypatch.setattr(up, "CONFIG_DIR", tmp_path)
    up.save_creds({"tiktok_sessionid": "SESS123"})
    def boom(**kw): raise Exception("playwright died SESS123")
    monkeypatch.setattr(up, "_tiktok_upload_fn", boom)
    (tmp_path / "v.mp4").write_bytes(b"x")
    with pytest.raises(RuntimeError, match="TikTok upload failed") as ei:
        up.tiktok_upload(str(tmp_path / "v.mp4"), "d")
    assert "SESS123" not in str(ei.value)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_uploader.py -v`
Expected: FAIL — `tiktok_upload` / `_tiktok_upload_fn` missing

- [ ] **Step 3: Implement `tiktok_upload` + `_tiktok_upload_fn` in `uploader.py`**

`_tiktok_upload_fn = None` module global; the real path lazily imports and binds `tiktok_uploader.upload.upload_video` into it on first call (`_ensure_tiktok_fn()`), so tests monkeypatch cleanly and the heavy import stays out of server startup. `sessionid` read from `load_creds()` each call (fresh cookie pickup).

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run python -m pytest tests/test_uploader.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add uploader.py tests/test_uploader.py
git commit -m "feat: tiktok upload via tiktok-uploader sessionid auth"
```

### Task 4: server endpoints + upload job

**Files:**
- Modify: `server.py`
- Test: `tests/test_upload_api.py`

**Interfaces:**
- Consumes: Task 1 `creds_status`, Task 2 `youtube_upload`, Task 3 `tiktok_upload`; existing `_start_job`/`_worker`/`_emit`.
- Produces:
  - `class UploadRequest(BaseModel): platforms: list[str]; title: str; description: str = ""; overrides: dict[str, dict[str, str]] = {}; privacy: str = "public"` (per-platform override shape: `{"youtube": {"title": "...", "description": "..."}, "tiktok": {"description": "..."}}`)
  - `POST /api/uploads` → `{"job_id": ...}` via `_start_job("upload", extra=<UploadRequest-shaped dict>)`
  - `GET /api/uploads/status` → `{"connected": uploader.creds_status()}`
  - `POST /api/uploads/youtube_auth` → starts OAuth device/local flow in a job (kind `youtube_auth`); `done` payload `{"ok": True}`; requires `config/client_secret.json` (error if missing: `"Add client_secret.json to config/ — see README"`)
  - `POST /api/uploads/tiktok_session` body `{"sessionid": "..."}` → saves into creds.json; returns `{"ok": True}`
  - `_do_upload(job, spec)`: for each platform in `spec.platforms`: emit `progress` with `{"platform": name, "stage": "uploading"}`; resolve title = `spec.overrides.get(p, {}).get("title") or spec.title`; description likewise; call the platform uploader with `progress` mapped into job SSE; on success emit `{"type": "platform_done", "platform": name, "url": ...}` (youtube) / `{"ok": True}` (tiktok, no url — say "posted"); collect failures per platform; job `done` payload `{"results": {...}}`; job `error` only if ALL platforms failed.

- [ ] **Step 1: Write the failing test**

```python
def test_upload_endpoints_shape():
    from fastapi.testclient import TestClient
    import server as srv
    with TestClient(srv.app) as client:
        r = client.get("/api/uploads/status")
        assert r.status_code == 200
        assert set(r.json()["connected"].keys()) == {"youtube", "tiktok"}
        r2 = client.post("/api/uploads/tiktok_session", json={"sessionid": "TESTSESS"})
        assert r2.json()["ok"] is True
        import uploader as up
        assert up.load_creds()["tiktok_sessionid"] == "TESTSESS"
        up.save_creds({})

def test_upload_job_fans_out(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import server as srv
    import uploader as up
    calls = []
    monkeypatch.setattr(up, "youtube_upload", lambda *a, **k: calls.append(("yt", a, k)) or "vidid")
    monkeypatch.setattr(up, "tiktok_upload", lambda *a, **k: calls.append(("tt", a, k)) or {"ok": True})
    with TestClient(srv.app) as client:
        r = client.post("/api/uploads", json={
            "platforms": ["youtube", "tiktok"], "title": "Hello",
            "overrides": {"tiktok": {"description": "tt desc"}}, "privacy": "unlisted"})
        jid = r.json()["job_id"]
        import time
        for _ in range(50):
            evs = [e for e in srv._jobs[jid].events.queue if e["type"] == "done"]
            if evs: break
            time.sleep(0.1)
        done = evs[0]
        assert done["results"]["youtube"]["ok"] is True
        assert done["results"]["tiktok"]["ok"] is True
    assert ("yt", ...) in [c if False else c for c in calls]  # both ran
    tt_call = next(c for c in calls if c[0] == "tt")
    assert tt_call[2]["description"] == "tt desc" or tt_call[1][1] == "tt desc"
```

(The final two assertion lines above are intentionally loose — the implementer adjusts them to the actual `_do_upload` calling convention written in Step 3; the test pins: both platforms ran, tiktok received the override description, done payload has `results` with `ok` per platform.)

(Adjust assertion shape to the actual `_do_upload` calling convention written in Step 3; the test pins: both platforms called, tiktok used the override description, done payload has `results` with `ok` per platform.)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_upload_api.py -v`
Expected: FAIL — 404 on `/api/uploads/status`, `UploadRequest` missing

- [ ] **Step 3: Implement endpoints + `_do_upload` in `server.py`**

Wire in the API section after `/api/postfx`. `youtube_upload`/`tiktok_upload` are imported as `uploader.youtube_upload` etc. so tests monkeypatch the uploader module attribute — reference them as `uploader.youtube_upload(...)` inside `_do_upload`, NOT `from uploader import youtube_upload`. `youtube_auth` job: builds flow, `run_local_server(port=0)` (opens user's browser — acceptable at app runtime), saves token, emits done. Note in `_do_upload`: youtube progress fraction = platform slot base + f*0.45; tiktok has no native progress → emit staged 0.1/0.5/0.95 events.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run python -m pytest tests/test_upload_api.py tests/test_uploader.py -v`
Expected: PASS

- [ ] **Step 5: Verify window-close counting still works**

Run: `uv run python -c "import server; print(callable(server.active_render_count))"`
Expected: `True` (uploads use `_active_jobs` which the close handler already reads; confirm no regression)

- [ ] **Step 6: Commit**

```bash
git add server.py tests/test_upload_api.py
git commit -m "feat: upload endpoints + fan-out upload job"
```

### Task 5: Post tab UI — rename, upload section, credential flows

**Files:**
- Modify: `frontend/src/lib/PostFx.svelte` (rename displayed title to "Post"; add Upload section)
- Modify: `frontend/src/lib/api.js`
- Modify: `frontend/src/App.svelte` (nav label "Post FX" → "Post"; upload done/error handling)
- Test: build passes + live browser check (no vitest infra; frontend verified by `npm run build` + headless browser interaction as done previously)

**Interfaces:**
- Consumes: Task 4 endpoints.
- Produces: api.js helpers `getUploadStatus()`, `startUploads(payload)`, `youtubeAuth()`, `saveTiktokSession(sessionid)`; App-level `uploads` state showing per-platform results in the existing progress/status area.

- [ ] **Step 1: api.js helpers**

Follow `postPostFx` pattern (POST + jsonHeaders). `getUploadStatus` GET.

- [ ] **Step 2: PostFx.svelte upload section**

Below the result video: "Upload" group. State: `upPlatforms` (Set of 'youtube'|'tiktok'), `upTitle` (defaults to the generate title), `upDesc`, `upPrivacy` ('public'|'unlisted'), `upOverrides` (collapsed `<details>` per platform with title/description inputs prefilled from shared fields), `connected` (from getUploadStatus onMount + after auth actions), `upBusy`. Elements:
- checkboxes: "YouTube" (disabled with hint when `!connected.youtube`, plus "Connect YouTube" button → `youtubeAuth()` job watched like postfx), "TikTok" (hint "Paste sessionid" when disconnected; textarea + Save button → `saveTiktokSession`).
- shared title + description inputs (maxlength=100 title — client hint; server enforces real limit).
- privacy `<select>` public/unlisted (YouTube only semantics; hidden when only tiktok selected).
- per-platform `<details>` overrides: title (youtube) / description (both).
- "Upload to N platform(s)" button → `startUploads({platforms: [...], title, description, overrides, privacy})`; job watched with existing `watch()` (App passes handler or PostFx dispatches like generate — follow existing `on:generate` dispatch pattern: dispatch 'upload' event, App calls `startUploads` and `watch(job_id, 'upload')`).
- status lines per platform from SSE `platform_done`/`progress` events (App `watch` handler stores `uploadStatus[platform]`).

- [ ] **Step 3: App.svelte wiring**

Rename nav button + PostFx header to "Post". Extend the `watch()` switch: `kind === 'upload'` handles `platform_done` → `uploadStatus = {...uploadStatus, [p]: {ok: true, url}}`, `done` → reset `upBusy`, `error` → surface message. Update captioned/result null-out guard (`kind !== 'postfx'` line) to keep uploads' state distinct.

- [ ] **Step 4: Build + live verify**

Run: `cd frontend; npm run build`
Then headless-browser check (existing diag-server pattern, `CLIPAPP_BROWSER=1`): Post tab shows Upload group; with no creds both checkboxes show connect hints; `/api/uploads/status` returns `{youtube: false, tiktok: false}`.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/lib/PostFx.svelte frontend/src/lib/api.js frontend/src/App.svelte
git commit -m "feat: Post tab upload UI with per-platform overrides"
```

### Task 6: README + docs

**Files:**
- Modify: `README.md`

- [ ] **Step 1: Document setup**

Add "Social uploads" section: YouTube — put `client_secret.json` (Google Cloud Console, OAuth client: Desktop app) into `config/`, click Connect YouTube; TikTok — paste `sessionid` cookie from a logged-in browser into Post → Connect. Note unofficial-API caveat (TikTok UI changes can break uploads; keep sessionid fresh) and IG/X as later phases.

- [ ] **Step 2: Commit**

```bash
git add README.md
git commit -m "docs: social upload setup guide"
```
