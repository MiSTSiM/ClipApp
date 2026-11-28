<script>
  import { onMount } from 'svelte';
  import MediaPanel from './lib/MediaPanel.svelte';
  import LayoutPanel from './lib/LayoutPanel.svelte';
  import SettingsPanel from './lib/SettingsPanel.svelte';
  import ChatPanel from './lib/ChatPanel.svelte';
  import VodFinder from './lib/VodFinder.svelte';
  import PostFx from './lib/PostFx.svelte';
import LibraryStrip from './lib/LibraryStrip.svelte';
import { getUploadStatus, startUploads, youtubeAuth, getWaveform } from './lib/api.js';
  import {
    getState,
    saveSettings,
    resetSettings,
    sendChat,
    startProcess,
    startRerender,
    postPostFx,
    subscribeJob
  } from './lib/api.js';

  let settings = {};
  let url = '';
  let view = 'studio';
  let hasClip = false;
  let rendered = false;
  let preview = null;
  let horizontal = null;
  let vertical = null;
  let frame = null;
  let frameWidth = 0;
  let frameHeight = 0;
  let duration = 0;
  let segments = null;
  let autoSegments = null;

  let status = 'Ready.';
  let progress = 0;
  let busy = false;
  let error = '';
  let bootError = '';

  let chatLog = [];
  let chatBusy = false;
  let captioned = null;
  let libraryKey = 0;
  let uploadStatus = {};
  let uploadBusy = false;
  let saving = false;      // drives the Save button's Saving…/Saved ✓ feedback

  async function refreshConnected() {
    try {
      const r = await getUploadStatus();
      uploadConnected = r.connected || {};
    } catch { /* ignore */ }
  }
  let uploadConnected = {};
  let suggestedTags = [];
  let waveform = [];
  let voiceProbs = [];
  let componentError = null;
  let copied = false;
  let copiedTimer;

  async function copyError(text) {
    try {
      await navigator.clipboard.writeText(String(text || ''));
    } catch {
      // Clipboard API can be blocked in some WebView contexts — fall back to
      // a temporary textarea, which works everywhere.
      const ta = document.createElement('textarea');
      ta.value = String(text || '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand('copy'); } catch { /* give up silently */ }
      ta.remove();
    }
    copied = true;
    clearTimeout(copiedTimer);
    copiedTimer = setTimeout(() => (copied = false), 1600);
  }

  // Crash guard: a throw inside a child component's init/reactive unmounts
  // the whole Svelte tree (blank page + dead nav). Catch it at the window,
  // show a recoverable message, and keep the nav working so the user can
  // switch tabs instead of restarting.
  function onWindowError(e) {
    const msg = (e && e.error && e.error.message) || (e && e.message) || 'Unknown error';
    componentError = msg;
    console.error('[app]', e.error || e);
    e.preventDefault && e.preventDefault();
    return true;
  }

  onMount(() => {
    window.addEventListener('error', onWindowError);
    window.addEventListener('unhandledrejection', (ev) => {
      const r = ev && ev.reason;
      componentError = (r && r.message) || String(r || 'Promise rejected');
    });
    return () => window.removeEventListener('error', onWindowError);
  });

  onMount(async () => {
    try {
      applyState(await getState());
      getWaveform().then((r) => { waveform = r.buckets || []; voiceProbs = r.probs || []; }).catch(() => {});
    } catch (e) {
      bootError = `Could not reach the backend: ${e.message}`;
    }
  });

  function applyState(s) {
    if (s.settings) settings = s.settings;
    hasClip = Boolean(s.has_clip);
    rendered = Boolean(s.rendered);
    if (!rendered) captioned = null;
    if (typeof s.url === 'string') url = s.url;
    if (s.has_preview && s.media?.preview) preview = s.media.preview;
    if (s.frame) {
      frame = s.frame;
      frameWidth = s.frame_width || 0;
      frameHeight = s.frame_height || 0;
    }
    if (typeof s.duration === 'number') duration = s.duration;
    if (s.has_clip) {
      getWaveform()
        .then((r) => {
          waveform = r.buckets || [];
          if (Array.isArray(r.probs)) voiceProbs = r.probs;
        })
        .catch(() => {});
    }
    if (Array.isArray(s.segments)) segments = s.segments;
    else if (s.segments === null) segments = null;
    if (Array.isArray(s.auto_segments)) autoSegments = s.auto_segments;
    else if (s.auto_segments === null) autoSegments = null;
    if (rendered && s.media) {
      horizontal = s.media.horizontal;
      vertical = s.media.vertical;
    }
  }

  function fail(e) {
    busy = false;
    error = e?.message || String(e);
  }

  async function onLibraryLoad(e) {
    const { url: libUrl, settings: s } = e.detail;
    settings = { ...settings, ...s };
    if (libUrl) url = libUrl;
    hasClip = true;
    rendered = false;
    horizontal = null;
    vertical = null;
    captioned = null;
    status = 'Clip restored from library — adjust and Re-Render.';
    libraryKey += 1;
  }

  async function processClip() {
    if (busy || uploadBusy) return;
    error = '';
    if (!url.trim()) {
      error = 'Paste a Twitch clip URL first.';
      return;
    }
    busy = true;
    progress = 0.02;
    status = 'Startingâ€¦';
    try {
      const { job_id } = await startProcess(url.trim());
      watch(job_id, 'process');
    } catch (e) {
      fail(e);
    }
  }

  async function rerender() {
    if (busy || uploadBusy) return;
    error = '';
    busy = true;
    progress = 0.02;
    status = 'Re-rendering current clipâ€¦';
    try {
      const { job_id } = await startRerender();
      watch(job_id, 'rerender');
    } catch (e) {
      fail(e);
    }
  }

  function watch(jobId, kind) {
    subscribeJob(jobId, {
      progress(msg) {
        if (typeof msg.fraction === 'number') progress = msg.fraction;
        if (msg.message) status = msg.message;
        if (kind === 'upload' && msg.platform) {
          uploadStatus = { ...uploadStatus, [msg.platform]: { ...(uploadStatus[msg.platform] || {}), ok: undefined } };
        }
      },
      platform_done(msg) {
        uploadStatus = { ...uploadStatus, [msg.platform]: { ok: true, url: msg.url || null } };
      },
      platform_error(msg) {
        uploadStatus = { ...uploadStatus, [msg.platform]: { ok: false, error: msg.message } };
      },
      done(msg) {
        busy = false;
        progress = 1;
        status = msg.status || 'Done.';
        if (kind === 'upload') {
          uploadBusy = false;
          if (msg.results) {
            for (const [p, r] of Object.entries(msg.results)) {
              uploadStatus = { ...uploadStatus, [p]: { ok: !!r.ok, url: r.url || null, error: r.error } };
            }
          }
          return;
        }
        if (kind === 'youtube_auth') {
          refreshConnected();
          return;
        }
        if (msg.settings) settings = msg.settings;
        libraryKey += 1;
        hasClip = true;
        rendered = !msg.open_editor;
        if (msg.preview) preview = msg.preview;
        if (msg.frame) {
          frame = msg.frame;
          frameWidth = msg.frame_width || 0;
          frameHeight = msg.frame_height || 0;
        }
        if (typeof msg.duration === 'number') duration = msg.duration;
        if (Array.isArray(msg.segments)) segments = msg.segments;
        else if (msg.segments === null) segments = null;
        if (Array.isArray(msg.auto_segments)) autoSegments = msg.auto_segments;
        else if (msg.auto_segments === null) autoSegments = null;
        if (msg.horizontal) horizontal = msg.horizontal;
        if (msg.vertical) vertical = msg.vertical;
        if (msg.captioned) captioned = msg.captioned;
        else if (kind !== 'postfx') captioned = null;
        if (Array.isArray(msg.suggested_tags)) suggestedTags = msg.suggested_tags;
      },
      error(msg) {
        busy = false;
        if (kind === 'upload') uploadBusy = false;
        error = msg.message || 'Render failed.';
      },
      close() {
        if (busy) fail(new Error('Lost connection to the backend.'));
        if (uploadBusy) {
          uploadBusy = false;
          error = 'Lost connection during upload.';
        }
      }
    });
  }

  async function onSaveSettings(e) {
    error = '';
    saving = true;
    try {
      const r = await saveSettings(e.detail);
      settings = r.settings;
      if (r.preview) preview = r.preview;
      if (Array.isArray(r.segments)) segments = r.segments;
      else if (r.segments === null) segments = null;
      if (Array.isArray(r.auto_segments)) autoSegments = r.auto_segments;
      else if (r.auto_segments === null) autoSegments = null;
      status = 'Settings saved â€” preview updated.';
    } catch (err) {
      error = err.message;
    } finally {
      saving = false;
    }
  }

  async function onCropChange(e) {
    // Send ONLY the delta: merging the full stale settings dump over the
    // server's live values resurrects old vod_pad (and any other screen's
    // recent save) — the third variant of the stale-snapshot stomp.
    const next = { ...settings, ...e.detail };
    settings = next;
    error = '';
    try {
      const r = await saveSettings(e.detail);
      settings = r.settings;
      if (r.preview) preview = r.preview;
      status = 'Crop updated â€” click Re-Render to apply.';
    } catch (err) {
      error = err.message;
    }
  }

  async function onSegmentsChange(e) {
    const next = { ...settings, ...e.detail };
    settings = next;
    error = '';
    try {
      const r = await saveSettings(e.detail);
      settings = r.settings;
      if (r.preview) preview = r.preview;
      status = 'Trim updated — click Re-Render to apply.';
    } catch (err) {
      error = err.message;
    }
  }

  async function onThresholdApplied(e) {
    // The timeline's Apply commits the dragged threshold as vad_threshold.
    const thr = Number(e.detail);
    if (!Number.isFinite(thr)) return;
    const next = { ...settings, vad_threshold: Math.round(thr * 1000) / 1000 };
    settings = next;
    try {
      const r = await saveSettings({ vad_threshold: Math.round(thr * 1000) / 1000 });
      settings = r.settings;
      status = 'Threshold applied to detection.';
    } catch (err) {
      error = err.message;
    }
  }

  async function onResetSettings() {
    error = '';
    try {
      const r = await resetSettings();
      settings = r.settings;
      if (r.preview) preview = r.preview;
      status = r.message || 'Settings reset.';
    } catch (err) {
      error = err.message;
    }
  }

  async function onChat(e) {
    const text = e.detail;
    chatLog = [...chatLog, { role: 'user', text }];
    chatBusy = true;
    error = '';
    try {
      const r = await sendChat(text);
      settings = r.settings;
      if (r.preview) preview = r.preview;
      chatLog = [...chatLog, { role: 'assistant', text: r.reply }];
    } catch (err) {
      chatLog = [
        ...chatLog,
        { role: 'assistant', text: err.message, error: true }
      ];
    } finally {
      chatBusy = false;
    }
  }

  async function onGeneratePostFx(e) {
    if (busy || uploadBusy) return;
    const spec = e.detail;   // the FULL Post-FX payload: title, font, captions,
    // plate/outline/color toggles, word mode, outro, extra_16x9 …
    error = '';
    if (!hasClip) {
      error = 'Process a clip first.';
      return;
    }
    busy = true;
    progress = 0.02;
    status = 'Starting Post FX…';
    try {
      // Two fixes live here: (1) delta only — never merge the stale full
      // settings snapshot; (2) the delta must carry EVERY Post-FX field —
      // dropping any means that control silently reverts to whatever was
      // last persisted (selection-time state) on the next generate.
      const r = await saveSettings({
        overlay_title: spec.title,
        overlay_font: spec.font,
        captions_enabled: spec.captions,
        overlay_fontsize_title: spec.title_size,
        overlay_fontsize_caption: spec.caption_size,
        overlay_caption_box: spec.caption_box,
        overlay_title_box: spec.title_box,
        overlay_outline_caption: spec.caption_outline,
        overlay_outline_title: spec.title_outline,
        overlay_color_caption: spec.caption_color,
        overlay_color_title: spec.title_color,
        caption_word_mode: spec.word_mode,
        outro_enabled: spec.outro_enabled,
        outro_xfade: spec.outro_xfade,
        extra_16x9: spec.extra_16x9
      });
      settings = r.settings;
      const { job_id } = await postPostFx(spec);
      watch(job_id, 'postfx');
    } catch (e) {
      fail(e);
    }
  }

  async function onUpload(e) {
    if (uploadBusy || busy) return;
    const payload = e.detail;
    error = '';
    if (!hasClip) {
      error = 'Process a clip first.';
      return;
    }
    if (!payload.platforms.length) {
      error = 'Pick at least one platform.';
      return;
    }
    uploadBusy = true;
    uploadStatus = {};
    progress = 0.02;
    status = 'Starting upload…';
    try {
      const { job_id } = await startUploads(payload);
      watch(job_id, 'upload');
    } catch (e) {
      uploadBusy = false;
      fail(e);
    }
  }

  async function onYouTubeAuth() {
    error = '';
    status = 'Opening Google sign-in…';
    try {
      const { job_id } = await youtubeAuth();
      watch(job_id, 'youtube_auth');
    } catch (e) {
      fail(e);
    }
  }

  function onVodOpen(e) {
    const msg = e.detail || {};
    if (msg.settings) settings = msg.settings;
    if (msg.preview) preview = msg.preview;
    if (msg.frame) {
      frame = msg.frame;
      frameWidth = msg.frame_width || 0;
      frameHeight = msg.frame_height || 0;
    }
    if (typeof msg.duration === 'number') duration = msg.duration;
    segments = Array.isArray(msg.segments) ? msg.segments : null;
    autoSegments = Array.isArray(msg.auto_segments) ? msg.auto_segments : null;
    hasClip = true;
    rendered = false;
    horizontal = null;
    vertical = null;
    captioned = null;
    busy = false;
    progress = 1;
    error = '';
    status = msg.status || 'Loaded the VOD moment into the editor.';
    view = 'studio';
  }

  $: percent = Math.round(Math.min(1, Math.max(0, progress)) * 100);
</script>

<div class="shell">
  <header class="top">
    <div class="brand">
      <div>
        <h1>ClipApp</h1>
        <p>Twitch clip screener &amp; vertical re-framer</p>
      </div>
    </div>
    <div class="badge" class:live={rendered}>
      {rendered ? 'clip ready' : hasClip ? 'clip loaded' : 'no clip'}
    </div>
  </header>

  <nav class="nav">
    <button class:active={view === 'studio'} on:click={() => { componentError = null; view = 'studio'; }}>
      Clip studio
    </button>
    <button class:active={view === 'postfx'} on:click={() => { componentError = null; view = 'postfx'; }}>
      Post
      {#if uploadBusy}
        <span class="navbadge" title="Upload in progress">↑</span>
      {/if}
    </button>
    <button class:active={view === 'vod'} on:click={() => { componentError = null; view = 'vod'; }}>
      VOD finder
    </button>
  </nav>

  {#if componentError}
    <div class="alert error">
      <span class="alert-msg">A UI error occurred: {componentError}</span>
      <button class="ghost small" on:click={() => copyError(componentError)}>{copied ? 'Copied ✓' : 'Copy'}</button>
      <button class="ghost small" on:click={() => (componentError = null)}>Dismiss</button>
      <button class="ghost small" on:click={() => location.reload()}>Reload</button>
    </div>
  {/if}

  {#if view === 'vod'}
    <VodFinder {settings} on:open={onVodOpen} />
  {:else if view === 'postfx'}
    {#if bootError}
      <div class="alert error">
        <span class="alert-msg">{bootError}</span>
        <button class="alert-copy" title="Copy the full error to the clipboard" on:click={() => copyError(bootError)}>{copied ? 'Copied ✓' : 'Copy'}</button>
      </div>
    {/if}
    <section class="status" aria-live="polite">
      <div class="bar" class:active={busy || progress >= 1}>
        <div class="fill" style={`width:${percent}%`}></div>
      </div>
      <div class="status-row">
        <span class="msg">
          {#if error}<span class="sicon warn">&#9888;</span>{:else if busy}<span class="sicon spin">&#8635;</span>{:else if percent >= 100}<span class="sicon ok">&#10003;</span>{/if}
          {status}
        </span>
        <span class="pct">{percent}%</span>
      </div>
      {#if error}
        <div class="alert error">
          <span class="alert-msg">{error}</span>
          <button
            class="alert-copy"
            title="Copy the full error to the clipboard"
            on:click={() => copyError(error)}
          >{copied ? 'Copied ✓' : 'Copy'}</button>
        </div>
      {/if}
    </section>
    <main class="studio">
      <PostFx
        {settings}
        {busy}
        {hasClip}
        captionedUrl={captioned}
        uploadStatus={uploadStatus}
        uploadBusy={uploadBusy}
        uploadConnected={uploadConnected}
        suggestedTags={suggestedTags}
        on:generate={onGeneratePostFx}
        on:upload={onUpload}
        on:youtube_auth={onYouTubeAuth}
        on:error={(e) => (error = e.detail.message)}
      />
    </main>
  {:else}
  {#if bootError}
    <div class="alert error">
      <span class="alert-msg">{bootError}</span>
      <button class="alert-copy" title="Copy the full error to the clipboard" on:click={() => copyError(bootError)}>{copied ? 'Copied ✓' : 'Copy'}</button>
    </div>
  {/if}

  <section class="controls">
    {#if !hasClip && !busy}
      <p class="empty-hint">
        Paste a <b>YouTube</b> or <b>Twitch</b> clip / VOD URL above, then
        Download &amp; Process. Crops, silence cuts and captions are automatic —
        tune anything afterward.
      </p>
    {/if}
    <input
      class="url"
      bind:value={url}
      placeholder="https://clips.twitch.tv/..."
      spellcheck="false"
      disabled={busy}
      on:keydown={(e) => e.key === 'Enter' && processClip()}
    />
    <button class="primary" on:click={processClip} disabled={busy || !url.trim()}>
      Download &amp; Process
    </button>
    <button class="ghost" on:click={rerender} disabled={busy || !hasClip}>Re-Render</button>
  </section>

  <section class="status" aria-live="polite">
    <div class="bar" class:active={busy || progress >= 1}>
      <div class="fill" style={`width:${percent}%`}></div>
    </div>
    <div class="status-row">
      <span class="msg">
        {#if error}<span class="sicon warn">&#9888;</span>{:else if busy}<span class="sicon spin">&#8635;</span>{:else if percent >= 100}<span class="sicon ok">&#10003;</span>{/if}
        {status}
      </span>
      <span class="pct">{percent}%</span>
    </div>
    {#if error}
      <div class="alert error">
        <span class="alert-msg">{error}</span>
        <button
          class="alert-copy"
          title="Copy the full error to the clipboard"
          on:click={() => copyError(error)}
        >{copied ? 'Copied ✓' : 'Copy'}</button>
      </div>
    {/if}
  </section>

  <LibraryStrip
    {busy}
    refreshKey={libraryKey}
    on:load={onLibraryLoad}
    on:error={(e) => (error = e.detail.message)}
  />

  <main class="studio">
      <MediaPanel
      {horizontal}
      {vertical}
      {rendered}
      {settings}
      {duration}
      {segments}
      {autoSegments}
      {waveform}
      {voiceProbs}
      {busy}
      on:segments={onSegmentsChange}
      on:thresholdApplied={onThresholdApplied}
    />
    <div class="lower">
      <div class="layout-col">
        <LayoutPanel
          {preview}
          {frame}
          {frameWidth}
          {frameHeight}
          {settings}
          {busy}
          on:change={onCropChange}
        />
        <SettingsPanel {settings} {busy} {saving} on:save={onSaveSettings} on:reset={onResetSettings} />
      </div>
      <ChatPanel
        log={chatLog}
        busy={chatBusy}
        disabled={!hasClip && !preview}
        on:send={onChat}
      />
    </div>
  </main>
  {/if}

  <footer class="foot">
    <span>Local pipeline Â· FFmpeg + Silero VAD + Ollama Â· 127.0.0.1:7860</span>
  </footer>
</div>

<style>
  .shell {
    max-width: 1500px;
    margin: 0 auto;
    padding: 22px 22px 40px;
    display: flex;
    flex-direction: column;
    gap: 16px;
  }
  .top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  h1 {
    margin: 0;
    font-size: 21px;
    letter-spacing: 0.03em;
    font-weight: 700;
  }
  .brand p {
    margin: 1px 0 0;
    font-size: 12px;
    color: var(--muted);
  }
  .badge {
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--muted);
    border: 1px solid var(--border);
    border-radius: 999px;
    padding: 6px 12px;
  }
  .badge.live {
    color: var(--accent);
    border-color: #1d4b45;
    background: #0c211f;
  }
  .empty-hint {
    width: 100%;
    margin: 0 0 8px;
    font-size: 12px;
    color: var(--muted);
    background: var(--panel-2, rgba(255, 255, 255, 0.04));
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 8px 12px;
  }
  .sicon {
    display: inline-block;
    margin-right: 6px;
    font-weight: 700;
  }
  .sicon.ok { color: #34d399; }
  .sicon.warn { color: #fbbf24; }
  .sicon.spin {
    display: inline-block;
    animation: spin 1.4s linear infinite;
    color: var(--accent, #38bdf8);
  }
  @keyframes spin {
    to { transform: rotate(360deg); }
  }
  .nav {
    display: flex;
    gap: 4px;
    border-bottom: 1px solid var(--border);
    padding-bottom: 2px;
  }
  .navbadge {
    display: inline-block;
    margin-left: 6px;
    background: var(--accent, #38bdf8);
    color: #06232f;
    border-radius: 999px;
    font-size: 10px;
    padding: 1px 6px;
    animation: pulse 1.2s ease-in-out infinite;
  }
  @keyframes pulse {
    0%, 100% { opacity: 1; }
    50% { opacity: 0.45; }
  }
  .nav button {
    background: transparent;
    border: 0;
    border-bottom: 2px solid transparent;
    border-radius: 0;
    color: var(--muted);
    padding: 8px 14px;
    font-size: 12.5px;
    font-weight: 600;
    cursor: pointer;
  }
  .nav button.active {
    color: var(--accent);
    border-bottom-color: var(--accent);
  }
  .controls {
    display: flex;
    gap: 10px;
  }
  .url {
    flex: 1;
    background: var(--panel);
    border: 1px solid var(--border);
    color: var(--text);
    border-radius: 11px;
    padding: 11px 14px;
    outline: none;
  }
  .url:focus {
    border-color: var(--accent-2);
  }
  button {
    border-radius: 11px;
    padding: 11px 18px;
    border: 1px solid var(--border);
    font-weight: 600;
    cursor: pointer;
    white-space: nowrap;
  }
  button:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
  .primary {
    background: linear-gradient(180deg, #2dd4bf, #14b8a6);
    color: #04231f;
    border-color: transparent;
  }
  .ghost {
    background: var(--panel);
    color: var(--text);
  }
  .ghost:hover:not(:disabled) {
    border-color: var(--accent-2);
  }
  .status {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .bar {
    height: 7px;
    border-radius: 999px;
    background: #0d141c;
    border: 1px solid var(--border);
    overflow: hidden;
  }
  .fill {
    height: 100%;
    width: 0;
    border-radius: 999px;
    background: linear-gradient(90deg, #38bdf8, #2dd4bf);
    transition: width 0.35s ease;
  }
  .status-row {
    display: flex;
    justify-content: space-between;
    gap: 12px;
    font-size: 12px;
    color: var(--muted);
  }
  .pct {
    font-variant-numeric: tabular-nums;
  }
  .alert {
    border-radius: 10px;
    padding: 10px 13px;
    font-size: 13px;
    line-height: 1.4;
    display: flex;
    align-items: center;
    gap: 10px;
  }
  .alert-msg {
    flex: 1;
    min-width: 0;
    user-select: text;
    -webkit-user-select: text;
    cursor: text;
    word-break: break-word;
  }
  .alert-copy {
    flex: none;
  }
  .alert.error {
    background: #240e0e;
    border: 1px solid #52201c;
    color: #fca5a5;
  }
  .studio {
    display: flex;
    flex-direction: column;
    gap: 16px;
  }
  .lower {
    display: grid;
    grid-template-columns: minmax(0, 1.6fr) minmax(320px, 0.7fr);
    gap: 16px;
    align-items: start;
  }
  .layout-col {
    display: flex;
    flex-direction: column;
    gap: 16px;
    min-width: 0;
  }
  .foot {
    color: var(--muted);
    font-size: 11px;
    text-align: center;
    padding-top: 8px;
  }
  @media (max-width: 1080px) {
    .lower {
      grid-template-columns: 1fr;
    }
    .controls {
      flex-wrap: wrap;
    }
  }
</style>
