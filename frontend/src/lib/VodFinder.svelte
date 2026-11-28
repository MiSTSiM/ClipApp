<script>
  import { onMount, createEventDispatcher } from 'svelte';
  import { getVod, startVodScan, selectVodMoment, subscribeJob, saveSettings, getSettings } from './api.js';

  export let settings = {};   // app settings; supplies the saved vod_pad default

  const dispatch = createEventDispatcher();

  let url = '';
  let scan = null;
  let pad = 45; // seconds of VOD context loaded on each side of a moment
  let padInit = false;
  let padSaveTimer;
  // Init ONLY from the live server value, fetched on mount. The App-level
  // `settings` prop is stale whenever another screen saved last, and a
  // reactive resync from it is what snapped the select back to 45s.
  onMount(async () => {
    if (padInit) return;
    padInit = true;
    try {
      const r = await getSettings();
      if (r?.settings && typeof r.settings.vod_pad === 'number') {
        pad = r.settings.vod_pad;
      }
    } catch { /* keep the 45s default; user can still pick */ }
  });
  function onPadChange() {
    clearTimeout(padSaveTimer);
    padSaveTimer = setTimeout(async () => {
      try {
        const r = await saveSettings({ vod_pad: pad });
        if (r && r.settings) pad = r.settings.vod_pad;  // adopt the clamped value
      } catch { /* keep local value; retry on next change */ }
    }, 600);
  }
  let status = 'Paste a YouTube VOD link to scan its transcript.';
  let progress = 0;
  let busy = false;
  let copied = false;
  let copiedTimer;

  async function copyError(text) {
    try {
      await navigator.clipboard.writeText(String(text || ''));
    } catch {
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
  let selecting = null; // index of the moment being loaded
  let error = '';

  onMount(async () => {
    try {
      const r = await getVod();
      if (r.scan) {
        scan = r.scan;
        url = scan.video?.url || '';
        status = `Loaded the last scan: ${scan.moments?.length || 0} moment(s).`;
        progress = 1;
      }
    } catch {
      /* backend may be starting; the user can scan manually */
    }
  });

  $: percent = Math.round(Math.min(1, Math.max(0, progress)) * 100);
  $: moments = scan?.moments || [];
  $: hasResults = Boolean(scan && scan.video);
  $: padSec = Number(pad) || 0;

  function fmt(t) {
    const total = Math.max(0, Number(t) || 0);
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = Math.floor(total % 60);
    if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
    return `${m}:${String(s).padStart(2, '0')}`;
  }

  function fmtSpan(t) {
    const total = Math.max(0, Number(t) || 0);
    const h = Math.floor(total / 3600);
    const m = Math.round((total % 3600) / 60);
    if (h > 0) return `${h}h ${m}m`;
    return `${m}m`;
  }

  function previewLines(m, padSeconds) {
    const lo = m.start - padSeconds;
    const hi = m.end + padSeconds;
    return (m.preview || []).filter((ln) => ln.t >= lo - 0.01 && ln.t <= hi + 0.01);
  }

  async function scanVod(refresh = false) {
    if (busy) return;
    if (!url.trim()) {
      error = 'Paste a YouTube VOD link first.';
      return;
    }
    error = '';
    busy = true;
    progress = 0.01;
    selecting = null;
    status = refresh ? 'Re-analyzing the transcript…' : 'Starting VOD scan…';
    try {
      const { job_id } = await startVodScan(url.trim(), refresh);
      subscribeJob(job_id, {
        progress(msg) {
          if (typeof msg.fraction === 'number') progress = msg.fraction;
          if (msg.message) status = msg.message;
        },
        done(msg) {
          busy = false;
          progress = 1;
          scan = msg;
          status = msg.status || 'Scan finished.';
        },
        error(msg) {
          busy = false;
          error = msg.message || 'VOD scan failed.';
        },
        close() {
          if (busy) {
            busy = false;
            error = 'Lost connection to the backend.';
          }
        }
      });
    } catch (e) {
      busy = false;
      error = e.message;
    }
  }

  async function useMoment(m, idx) {
    if (busy || selecting !== null) return;
    error = '';
    selecting = idx;
    status = `Loading ${fmt(m.start)}–${fmt(m.end)} into the editor…`;
    progress = 0.05;
    try {
      const { job_id } = await selectVodMoment(m.start, m.end, Number(pad) || 0);
      subscribeJob(job_id, {
        progress(msg) {
          if (typeof msg.fraction === 'number') progress = msg.fraction;
          if (msg.message) status = msg.message;
        },
        done(msg) {
          selecting = null;
          progress = 1;
          status = msg.status || 'Loaded into the editor.';
          dispatch('open', msg);
        },
        error(msg) {
          selecting = null;
          error = msg.message || 'Could not load that moment.';
        },
        close() {
          if (selecting !== null) {
            selecting = null;
            error = 'Lost connection to the backend.';
          }
        }
      });
    } catch (e) {
      selecting = null;
      error = e.message;
    }
  }
</script>

<section class="vod">
  <header class="vod-head">
    <div>
      <h2>VOD Finder</h2>
      <p>
        Scan a YouTube VOD's captions with the local model to surface short-form
        moments. Nothing is downloaded until you open a moment.
      </p>
    </div>
    <span class="model" title="Set CLIP_FINDER_MODEL to use another Ollama model">
      {scan?.model || 'local model'}
    </span>
  </header>

  <div class="controls">
    <input
      class="url"
      bind:value={url}
      placeholder="https://www.youtube.com/watch?v=…"
      spellcheck="false"
      disabled={busy || selecting !== null}
      on:keydown={(e) => e.key === 'Enter' && scanVod(false)}
    />
    <button class="primary" on:click={() => scanVod(false)} disabled={busy || selecting !== null || !url.trim()}>
      {busy ? 'Scanning…' : 'Find moments'}
    </button>
    <button
      class="ghost"
      on:click={() => scanVod(true)}
      disabled={busy || selecting !== null || !url.trim()}
      title="Re-run the model on the cached transcript"
    >
      Re-analyze
    </button>
    <label class="pad" title="Extra VOD time downloaded around the chosen moment">
      <span>context</span>
      <select bind:value={pad} on:change={onPadChange} disabled={busy || selecting !== null}>
        <option value={0}>none</option>
        <option value={15}>±15s</option>
        <option value={30}>±30s</option>
        <option value={45}>±45s</option>
        <option value={60}>±60s</option>
        <option value={90}>±90s</option>
        <option value={120}>±2 min</option>
        <option value={180}>±3 min</option>
      </select>
    </label>
  </div>

  <div class="status" aria-live="polite">
    <div class="bar" class:active={busy || progress >= 1}>
      <div class="fill" style={`width:${percent}%`}></div>
    </div>
    <div class="status-row">
      <span class="msg">{status}</span>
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
  </div>

  {#if hasResults}
    <div class="summary">
      <div class="video">
        <h3>{scan.video.title}</h3>
        <p>
          {#if scan.video.uploader}{scan.video.uploader} · {/if}
          {fmt(scan.video.duration)} long
          {#if scan.transcript?.lines}
            · {scan.transcript.lines} caption lines
          {/if}
          · {scan.windows || 0} window(s) scanned
          {#if scan.cached}<span class="tag">cached</span>{/if}
        </p>
      </div>
      <span class="count">{moments.length} moment{moments.length === 1 ? '' : 's'}</span>
    </div>

    <p class="note">
      Opening a moment replaces the clip currently loaded in Clip studio. It
      downloads the moment plus <strong>{padSec}s of context on each side</strong>,
      detects the layout, removes silence, and keeps the speech inside the picked
      moment. The extra context stays visible in gray on the timeline so you can
      add it back without downloading again.
    </p>

    {#if moments.length}
      <ol class="moments">
        {#each moments as m, i}
          <li class="moment">
            <div class="rank">{i + 1}</div>
            <img
              class="thumb"
              src="/api/vod_thumb?video_id={scan.video.id}&t={Math.round((m.start + m.end) / 2 * 2) / 2}"
              alt=""
              loading="lazy"
              on:error={(e) => (e.currentTarget.style.display = 'none')}
            />
            <div class="body">
              <div class="moment-head">
                <span class="time">{fmt(m.start)} – {fmt(m.end)}</span>
                <span class="dur">{m.duration.toFixed(1)}s</span>
                {#if m.speech_density != null}
                  <span class="dens" title="Caption lines per second (speech density)">
                    {m.speech_density.toFixed(1)} ln/s
                  </span>
                {/if}
                <span class="score" title="Model confidence">{m.score}</span>
              </div>
              <h4>{m.title}</h4>
              {#if m.reason}<p class="reason">{m.reason}</p>{/if}
              {#if m.preview?.length}
                <div class="transcript">
                  <div class="transcript-head">
                    <span>Transcript</span>
                    <span>{padSec ? `±${padSec}s context` : 'picked moment only'}</span>
                  </div>
                  <div class="lines" title="Bright lines are inside the picked moment; dimmed lines are the downloaded context">
                    {#each previewLines(m, padSec) as ln}
                      <p class="line" class:in-moment={ln.moment}>
                        <span class="lt">{fmt(ln.t)}</span>
                        <span class="lt-text">{ln.text}</span>
                      </p>
                    {/each}
                  </div>
                </div>
              {:else if m.excerpt}
                <blockquote>{m.excerpt}</blockquote>
              {/if}
            </div>
            <button
              class="use"
              on:click={() => useMoment(m, i)}
              disabled={busy || selecting !== null}
            >
              {selecting === i ? 'Loading…' : 'Edit this clip'}
            </button>
          </li>
        {/each}
      </ol>
    {:else}
      <div class="empty">
        No moments stood out in this transcript. Try <strong>Re-analyze</strong>,
        a longer VOD, or a larger model via <code>CLIP_FINDER_MODEL</code>.
      </div>
    {/if}
  {:else if !busy}
    <div class="empty intro">
      <strong>How it works</strong>
      yt-dlp grabs the video's caption track (no video download), the transcript is
      split into overlapping windows, and the local Ollama model picks funny or
      self-contained moments by transcript line id. Timestamps are mapped back in
      Python, so the model can't invent one.
    </div>
  {/if}
</section>

<style>
  .vod {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 18px;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .vod-head {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 12px;
  }
  .vod-head h2 {
    margin: 0;
    font-size: 15px;
    letter-spacing: 0.02em;
    text-transform: uppercase;
    color: var(--accent);
  }
  .vod-head p {
    margin: 5px 0 0;
    font-size: 12.5px;
    color: var(--muted);
    max-width: 70ch;
  }
  .model {
    font-size: 11px;
    color: var(--muted);
    border: 1px solid var(--border);
    border-radius: 999px;
    padding: 4px 10px;
    white-space: nowrap;
  }
  .controls {
    display: flex;
    gap: 10px;
    flex-wrap: wrap;
  }
  .url {
    flex: 1;
    min-width: 260px;
    background: var(--panel-2, #141a21);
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
    padding: 11px 16px;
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
  .pad {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 11.5px;
    color: var(--muted);
    white-space: nowrap;
  }
  .pad select {
    background: var(--panel-2, #141a21);
    border: 1px solid var(--border);
    color: var(--text);
    border-radius: 9px;
    padding: 9px 8px;
    font: inherit;
    font-size: 12px;
    cursor: pointer;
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
  .msg {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .pct {
    font-variant-numeric: tabular-nums;
  }
  .alert.error {
    background: #2a1417;
    border: 1px solid #7f1d1d;
    color: #fecaca;
    border-radius: 9px;
    padding: 9px 12px;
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
    white-space: nowrap;
    font-size: 12.5px;
  }
  .summary {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    border-top: 1px solid var(--border);
    padding-top: 12px;
  }
  .summary h3 {
    margin: 0;
    font-size: 14px;
  }
  .summary p {
    margin: 4px 0 0;
    font-size: 12px;
    color: var(--muted);
  }
  .tag {
    margin-left: 6px;
    border: 1px solid var(--border);
    border-radius: 999px;
    padding: 1px 7px;
    font-size: 10px;
    text-transform: uppercase;
    letter-spacing: 0.06em;
  }
  .count {
    font-size: 12px;
    color: var(--muted);
    white-space: nowrap;
  }
  .note {
    margin: -4px 0 0;
    font-size: 11.5px;
    color: var(--muted);
    font-style: italic;
  }
  .moments {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .moment {
    display: flex;
    gap: 12px;
    align-items: flex-start;
    background: var(--panel-2, #141a21);
    border: 1px solid var(--border);
    border-radius: 11px;
    padding: 12px;
  }
  .thumb {
    width: 106px;
    height: 60px;
    flex: none;
    object-fit: cover;
    border-radius: 7px;
    border: 1px solid var(--border);
    background: #000;
  }
  .dens {
    font-size: 11px;
    color: var(--muted);
    background: rgba(45, 212, 191, 0.1);
    border-radius: 6px;
    padding: 1px 6px;
  }
  .rank {
    width: 26px;
    height: 26px;
    flex: none;
    display: grid;
    place-items: center;
    border-radius: 8px;
    background: rgba(45, 212, 191, 0.12);
    color: var(--accent);
    font-size: 12px;
    font-weight: 700;
  }
  .body {
    flex: 1;
    min-width: 0;
  }
  .moment-head {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 11px;
  }
  .time {
    color: var(--accent-2, #38bdf8);
    font-weight: 600;
    font-variant-numeric: tabular-nums;
  }
  .dur {
    color: var(--muted);
  }
  .score {
    margin-left: auto;
    font-size: 10px;
    font-weight: 700;
    color: #04231f;
    background: var(--accent);
    border-radius: 999px;
    padding: 1px 7px;
  }
  .body h4 {
    margin: 5px 0 0;
    font-size: 13.5px;
  }
  .reason {
    margin: 4px 0 0;
    font-size: 12px;
    color: var(--muted);
  }
  .transcript {
    margin: 8px 0 0;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: rgba(0, 0, 0, 0.16);
    overflow: hidden;
  }
  .transcript-head {
    display: flex;
    justify-content: space-between;
    gap: 10px;
    padding: 5px 9px;
    border-bottom: 1px solid var(--border);
    font-size: 10px;
    text-transform: uppercase;
    letter-spacing: 0.07em;
    color: var(--muted);
  }
  .lines {
    max-height: 18em;
    overflow-y: auto;
    padding: 5px 9px 7px;
    scrollbar-width: thin;
  }
  .line {
    display: flex;
    gap: 8px;
    margin: 0;
    padding: 2px 5px;
    border-left: 2px solid transparent;
    border-radius: 3px;
    font-size: 11.5px;
    line-height: 1.45;
    color: #77828e;
  }
  .line.in-moment {
    border-left-color: var(--accent);
    background: rgba(45, 212, 191, 0.1);
    color: #d7e2ea;
  }
  .lt {
    flex: none;
    min-width: 3.6em;
    color: #5d6873;
    font-variant-numeric: tabular-nums;
  }
  .line.in-moment .lt {
    color: var(--accent);
  }
  .lt-text {
    min-width: 0;
  }
  blockquote {
    margin: 8px 0 0;
    padding: 7px 10px;
    border-left: 2px solid var(--border);
    color: #b8c4cf;
    font-size: 11.5px;
    line-height: 1.45;
  }
  .use {
    flex: none;
    align-self: center;
    font-size: 12px;
    padding: 8px 12px;
    background: rgba(255, 255, 255, 0.04);
    color: var(--text);
  }
  .use:hover:not(:disabled) {
    border-color: var(--accent);
    color: var(--accent);
  }
  .empty {
    border: 1px dashed var(--border);
    border-radius: 11px;
    padding: 16px;
    color: var(--muted);
    font-size: 12.5px;
    line-height: 1.55;
  }
  .empty.intro strong {
    display: block;
    color: var(--text);
    margin-bottom: 4px;
  }
  code {
    background: rgba(255, 255, 255, 0.06);
    border-radius: 4px;
    padding: 1px 4px;
  }
</style>
