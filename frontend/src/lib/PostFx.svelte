<script>
  import { createEventDispatcher, onMount } from 'svelte';
  import { getFonts, saveDefaults, getUploadStatus, saveTiktokSession } from './api.js';

  export let settings = {};
  export let busy = false;
  export let hasClip = false;
  export let captionedUrl = null;

  const dispatch = createEventDispatcher();

  let title = '';
  let font = '';
  let captions = false;
  let fonts = [];
  let capSize = 34;
  let titleSize = 56;
  let capBox = true;
  let titleBox = true;
  let capOutline = 2;
  let titleOutline = 2;
  let capColor = '#ffffff';
  let titleColor = '#ffffff';
  let wordMode = true;
  let outroOn = false;
  let outroXfade = 0.5;
  let outroOverride = null;   // { path, name } | null
  let dropOver = false;
  let uploadingOutro = false;
  let extra169 = false;
  let defaultsSaved = false;
  // Last-seen prop values: reactive sync fires only when the server changes
  // them, so local edits (clearing the title, unchecking captions) win.
  let seen = { title: undefined, font: undefined, captions: undefined, capSize: undefined, titleSize: undefined, capBox: undefined, wordMode: undefined, titleBox: undefined, capOutline: undefined, titleOutline: undefined, capColor: undefined, titleColor: undefined, outroOn: undefined, outroXfade: undefined, extra169: undefined };

  onMount(async () => {
    try {
      const r = await getFonts();
      fonts = r.fonts || [];
      if (!font) {
        const dortmund = fonts.find((f) => /dortmund/i.test(f.name));
        font = (dortmund || fonts[0] || {}).path || '';
      }
    } catch {
      fonts = [];
    }
  });

  $: {
    const t = settings?.overlay_title;
    if (t !== undefined && t !== seen.title) {
      seen.title = t;
      title = t;
    }
    const f = settings?.overlay_font;
    if (f !== undefined && f !== seen.font) {
      seen.font = f;
      if (f) font = f;
    }
    const c = settings?.captions_enabled;
    if (c !== undefined && c !== seen.captions) {
      seen.captions = c;
      captions = c;
    }
    // Styling fields sync ONLY when the server's value actually changes —
    // an unconditional assign here re-runs on every flush and snaps the
    // slider back mid-drag (same bug class as the SettingsPanel freeze).
    const cs = settings?.overlay_fontsize_caption;
    if (typeof cs === 'number' && cs !== seen.capSize) {
      seen.capSize = cs;
      capSize = cs;
    }
    const ts = settings?.overlay_fontsize_title;
    if (typeof ts === 'number' && ts !== seen.titleSize) {
      seen.titleSize = ts;
      titleSize = ts;
    }
    const cb = settings?.overlay_caption_box;
    if (typeof cb === 'boolean' && cb !== seen.capBox) {
      seen.capBox = cb;
      capBox = cb;
    }
    const wm = settings?.caption_word_mode;
    if (typeof wm === 'boolean' && wm !== seen.wordMode) {
      seen.wordMode = wm;
      wordMode = wm;
    }
    const tb = settings?.overlay_title_box;
    if (typeof tb === 'boolean' && tb !== seen.titleBox) {
      seen.titleBox = tb;
      titleBox = tb;
    }
    const co = settings?.overlay_outline_caption;
    if (typeof co === 'number' && co !== seen.capOutline) {
      seen.capOutline = co;
      capOutline = co;
    }
    const to = settings?.overlay_outline_title;
    if (typeof to === 'number' && to !== seen.titleOutline) {
      seen.titleOutline = to;
      titleOutline = to;
    }
    const cc = settings?.overlay_color_caption;
    if (typeof cc === 'string' && cc !== seen.capColor) {
      seen.capColor = cc;
      capColor = cc;
    }
    const tc = settings?.overlay_color_title;
    if (typeof tc === 'string' && tc !== seen.titleColor) {
      seen.titleColor = tc;
      titleColor = tc;
    }
    const oe = settings?.outro_enabled;
    if (typeof oe === 'boolean' && oe !== seen.outroOn) {
      seen.outroOn = oe;
      outroOn = oe;
    }
    const ox = settings?.outro_xfade;
    if (typeof ox === 'number' && ox !== seen.outroXfade) {
      seen.outroXfade = ox;
      outroXfade = ox;
    }
    const ex = settings?.extra_16x9;
    if (typeof ex === 'boolean' && ex !== seen.extra169) {
      seen.extra169 = ex;
      extra169 = ex;
    }
  }

  function onOutroDrop(e) {
    dropOver = false;
    const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (!f) return;
    if (!/\.(mp4|mov|mkv|webm|avi)$/i.test(f.name)) {
      dispatch('error', { message: 'Outro must be a video file (mp4/mov/mkv/webm/avi)' });
      return;
    }
    // pywebview/WebView2 exposes the real path; browsers don't, so upload
    // the bytes instead and use the server-side copy.
    if (f.path) {
      outroOverride = { path: f.path, name: f.name };
      return;
    }
    uploadingOutro = true;
    const ext = (f.name.split('.').pop() || 'mp4').toLowerCase();
    fetch('/api/outro_upload', { method: 'POST', body: f })
      .then((r) => r.json())
      .then((r) => {
        if (r.ok) outroOverride = { path: r.path, name: f.name };
        else dispatch('error', { message: r.error || 'Outro upload failed' });
      })
      .catch((e2) => dispatch('error', { message: `Outro upload failed: ${e2.message || e2}` }))
      .finally(() => (uploadingOutro = false));
  }

  function generate() {
    dispatch('generate', {
      title: title.trim(),
      font,
      captions,
      title_size: titleSize,
      caption_size: capSize,
      caption_box: capBox,
      title_box: titleBox,
      caption_outline: capOutline,
      title_outline: titleOutline,
      caption_color: capColor,
      title_color: titleColor,
      word_mode: wordMode,
      outro_enabled: outroOn,
      outro_xfade: outroXfade,
      outro_path_override: outroOverride ? outroOverride.path : '',
      extra_16x9: extra169
    });
  }
  async function savePostFxDefaults() {
    try {
      await saveDefaults({
        overlay_fontsize_title: titleSize,
        overlay_fontsize_caption: capSize,
        overlay_caption_box: capBox,
        overlay_title_box: titleBox,
        overlay_outline_caption: capOutline,
        overlay_outline_title: titleOutline,
        overlay_color_caption: capColor,
        overlay_color_title: titleColor,
        captions_enabled: captions,
        caption_word_mode: wordMode,
        overlay_font: font
      });
      defaultsSaved = true;
      setTimeout(() => (defaultsSaved = false), 2500);
    } catch (e) {
      dispatch('error', { message: `Could not save defaults: ${e.message || e}` });
    }
  }

  // --- Upload section -------------------------------------------------------
  export let uploadStatus = {};      // per-platform live status from App
  export let uploadBusy = false;
  export let uploadConnected = {};   // refreshed by App after connect/save
  export let suggestedTags = [];     // from the last Post FX run

  let connected = { youtube: false, tiktok: false };
  $: if (uploadConnected && (uploadConnected.youtube !== connected.youtube ||
      uploadConnected.tiktok !== connected.tiktok)) {
    connected = { ...connected, ...uploadConnected };
  }
  let upTitle = '';
  let upDesc = '';
  $: suggested = suggestedTags || [];
  let descSaved = false;
  let descSaveTimer;
  let seenDescSeed = false;   // seed the description template only once
  let upTags = '';
  let upPrivacy = 'public';
let ttDraft = false;
  let upYt = true;
  let upTt = false;
  let ytTitleOverride = '';
  let ttDescOverride = '';
  let showYtOverride = false;
  let showTtOverride = false;
  let ttSession = '';
  let sessSaved = false;

  onMount(async () => {
    try {
      connected = (await getUploadStatus()).connected || connected;
    } catch { /* stay disconnected */ }
  });

  $: seedDescription(settings);
  function seedDescription(settings) {
    if (seenDescSeed) return;
    const d = settings?.upload_description_default;
    if (typeof d === 'string' && d && !upDesc.trim()) {
      upDesc = d;
      seenDescSeed = true;
    }
  }

  function addTag(tag) {
    const t = String(tag || '').trim();
    if (!t) return;
    const cur = upTags.split(',').map(s => s.trim()).filter(Boolean);
    if (cur.some(s => s.toLowerCase() === t.toLowerCase())) return;
    upTags = [...cur, t].join(', ');
  }

  async function saveDescriptionDefault() {
    try {
      await saveDefaults({ upload_description_default: upDesc });
      descSaved = true;
      clearTimeout(descSaveTimer);
      descSaveTimer = setTimeout(() => { descSaved = false; }, 1600);
    } catch { /* surfaced via the button staying unchanged; non-fatal */ }
  }

  let ytConnecting = false;

  async function connectYouTube() {
    if (ytConnecting) return;
    ytConnecting = true;
    try {
      dispatch('youtube_auth');
    } catch (e) {
      dispatch('error', { message: `YouTube connect failed: ${e.message || e}` });
    } finally {
      // The connect job's done handler refreshes connected status; release
      // the click guard after a beat so a failed silent dispatch retries.
      setTimeout(() => (ytConnecting = false), 3000);
    }
  }

  async function saveSession() {
    const sid = ttSession.trim();
    if (!sid) return;
    try {
      const r = await saveTiktokSession(sid);
      connected = r.connected || connected;
      ttSession = '';
      sessSaved = true;
      setTimeout(() => (sessSaved = false), 2500);
    } catch (e) {
      dispatch('error', { message: `Could not save sessionid: ${e.message || e}` });
    }
  }

  function upload() {
    const platforms = [upYt && 'youtube', upTt && 'tiktok'].filter(Boolean);
    const overrides = {};
    if (upYt && ytTitleOverride.trim()) overrides.youtube = { title: ytTitleOverride.trim() };
    if (upTt && ttDescOverride.trim()) overrides.tiktok = { description: ttDescOverride.trim() };
    dispatch('upload', {
      platforms,
      title: upTitle.trim(),
      description: upDesc.trim(),
      tags: upTags.split(',').map((t) => t.trim()).filter(Boolean),
      overrides,
      privacy: upPrivacy,
      tiktok_draft: ttDraft
    });
  }

    $: {
      const t = settings?.overlay_title;
      if (t !== undefined && t !== seen.title) {
        seen.title = t;
        // Only seed an EMPTY field — never stomp a cleared one (same
        // prop-loop class the settings panel shipped with).
        if (!upTitle) upTitle = t;
      }
    }
  $: upCount = [upYt, upTt].filter(Boolean).length;
</script>

<section class="panel">
  <header>
    {#if hasClip}
      <section class="outrowrap">
        <label class="field check">
          <input type="checkbox" bind:checked={outroOn} disabled={busy} />
          <span>Stitch outro onto shorts (crossfade)</span>
        </label>
        {#if outroOn}
          <label class="field">
            <span>Crossfade <em>{outroXfade.toFixed(1)}s</em></span>
            <input type="range" min="0.2" max="1.5" step="0.1" bind:value={outroXfade} disabled={busy} />
          </label>
          <div
            class="dropzone"
            class:over={dropOver}
            role="button"
            tabindex="0"
            on:dragover|preventDefault={() => (dropOver = true)}
            on:dragleave={() => (dropOver = false)}
            on:drop|preventDefault={onOutroDrop}
          >
            {#if outroOverride}
              <span class="ovname">{outroOverride.name}</span>
              <button type="button" class="mini" disabled={busy}
                on:click={() => (outroOverride = null)}>reset to default</button>
            {:else}
              <span>Drop a video here to use as this render's outro</span>
            {/if}
          </div>
        {/if}
        <label class="field check">
          <input type="checkbox" bind:checked={extra169} disabled={busy} />
          <span>Also render 16:9 (outro leads as intro)</span>
        </label>
      </section>
    {/if}

    <label class="field check">
      <input type="checkbox" bind:checked={wordMode} disabled={busy} />
      <span>Word-timed captions</span>
    </label>
    <small class="hint">
      Word-timed shows a few words at a time in sync with speech. Uncheck for
      full-line captions — better when several people speak over each other.
    </small>

    <h2>Post</h2>
    <p class="sub">
      Burn a title and rolling captions into the vertical clip, then upload it
      to YouTube and TikTok. The uncaptioned export stays untouched.
    </p>
  </header>

  <div class="group">
    <label class="field">
      <span>Title</span>
      <!-- svelte-ignore a11y-autofocus -->
      <input
        bind:value={title}
        placeholder="Big on-screen title (fades out after ~2s)"
        maxlength="80"
        disabled={busy}
      />
    </label>

    <label class="field">
      <span>Font</span>
      <select bind:value={font} disabled={busy || fonts.length === 0}>
        {#each fonts as f}
          <option value={f.path}>{f.name}</option>
        {/each}
      </select>
      <small>Installed on this machine; Dortmund ExtraBold is the default.</small>
    </label>

    <label class="field check">
      <input type="checkbox" bind:checked={captions} disabled={busy} />
      <span>Include captions (rolling, from speech)</span>
    </label>

    <label class="field check">
      <input type="checkbox" bind:checked={wordMode} disabled={busy} />
      <span>Word-timed captions
        <small>off = one full line at a time (better when several people talk over each other)</small>
      </span>
    </label>

    <label class="field">
      <span>Title size <em>{titleSize}px</em></span>
      <div class="sizerow">
        <input
          type="range"
          min="24"
          max="120"
          step="1"
          bind:value={titleSize}
          disabled={busy}
        />
        <input
          class="sizenumber"
          type="number"
          min="12"
          max="240"
          step="1"
          bind:value={titleSize}
          disabled={busy}
        />
      </div>
    </label>

    {#if captions}
      <label class="field">
        <span>Caption size <em>{capSize}px</em></span>
        <div class="sizerow">
          <input
            type="range"
            min="24"
            max="80"
            step="1"
            bind:value={capSize}
            disabled={busy}
          />
          <input
            class="sizenumber"
            type="number"
            min="12"
            max="200"
            step="1"
            bind:value={capSize}
            disabled={busy}
          />
        </div>
      </label>

      <label class="field">
        <span>Caption outline <em>{capOutline}px</em></span>
        <div class="sizerow">
          <input type="range" min="0" max="10" step="1" bind:value={capOutline} disabled={busy} />
          <input class="sizenumber" type="number" min="0" max="20" step="1" bind:value={capOutline} disabled={busy} />
        </div>
      </label>

      <label class="field">
        <span>Caption color</span>
        <div class="sizerow">
          <input type="color" bind:value={capColor} disabled={busy} />
          <input class="sizenumber" type="text" bind:value={capColor} disabled={busy} />
        </div>
      </label>

      <label class="field check">
        <input type="checkbox" bind:checked={capBox} disabled={busy} />
        <span>Caption background plate</span>
      </label>
      <small class="hint">
        Uncheck for clean outlined text with no black box behind it.
      </small>
    {/if}

    <label class="field">
      <span>Title outline <em>{titleOutline}px</em></span>
      <div class="sizerow">
        <input type="range" min="0" max="10" step="1" bind:value={titleOutline} disabled={busy} />
        <input class="sizenumber" type="number" min="0" max="20" step="1" bind:value={titleOutline} disabled={busy} />
      </div>
    </label>

    <label class="field">
      <span>Title color</span>
      <div class="sizerow">
        <input type="color" bind:value={titleColor} disabled={busy} />
        <input class="sizenumber" type="text" bind:value={titleColor} disabled={busy} />
      </div>
    </label>

    <label class="field check">
      <input type="checkbox" bind:checked={titleBox} disabled={busy} />
      <span>Title background plate</span>
    </label>
    <small class="hint">
      Uncheck for clean outlined title text with no black box behind it.
    </small>

    <small class="hint">
      VOD-finder clips use the cached transcript (instant). Direct clip URLs
      run local speech-to-text instead — roughly 30–60s the first time, and
      the model downloads once (~475MB).
    </small>
    <button
      class="ghost"
      on:click={savePostFxDefaults}
      disabled={busy}
    >
      {defaultsSaved ? 'Saved ✓' : 'Save Post FX as defaults'}
    </button>
  </div>

  <div class="actions">
    <button class="primary" on:click={generate} disabled={busy || !hasClip}>
      {busy ? 'Working…' : 'Generate captioned clip'}
    </button>
  </div>

  {#if captionedUrl}
    <div class="result">
      <h3>Result</h3>
      <video src={captionedUrl} controls playsinline>→</video>
    </div>
  {/if}

  <div class="group uploadbox">
    <h3>Upload</h3>

    <div class="plat">
      <label class="field check">
        <input type="checkbox" bind:checked={upYt} disabled={uploadBusy} />
        <span>YouTube {connected.youtube ? '✓ connected' : ''}</span>
      </label>
      {#if !connected.youtube}
        <button class="ghost small" on:click={connectYouTube} disabled={uploadBusy}>
          Connect YouTube
        </button>
      {/if}
    </div>

    <div class="plat">
      <label class="field check">
        <input type="checkbox" bind:checked={upTt} disabled={uploadBusy} />
        <span>TikTok {connected.tiktok ? '✓ session saved' : ''}</span>
      </label>
      {#if !connected.tiktok}
        <div class="sessrow">
          <input
            bind:value={ttSession}
            placeholder="Paste sessionid cookie"
            disabled={uploadBusy}
          />
          <button class="ghost small" on:click={saveSession} disabled={uploadBusy || !ttSession.trim()}>
            {sessSaved ? 'Saved ✓' : 'Save'}
          </button>
        </div>
        <small class="hint">
          Log into tiktok.com in your browser, copy the `sessionid` cookie
          (DevTools → Application → Cookies), paste it here.
        </small>
      {/if}
    </div>

    <label class="field">
      <span>Title (applies to all platforms)</span>
      <input bind:value={upTitle} maxlength="100" placeholder="Clip title" disabled={uploadBusy} />
    </label>

    <label class="field">
      <span>Description</span>
      <textarea bind:value={upDesc} rows="4" placeholder="Description / caption text" disabled={uploadBusy} />
      <button
        class="ghost small"
        on:click={saveDescriptionDefault}
        disabled={uploadBusy}
      >{descSaved ? 'Saved ✓' : 'Save description as default'}</button>
    </label>

    <label class="field">
      <span>Tags (comma-separated)</span>
      <input bind:value={upTags} placeholder="clips, funny" disabled={uploadBusy} />
      <small>YouTube: added as video tags. TikTok: appended as #hashtags.</small>
      {#if suggested.length}
        <div class="chips">
          {#each suggested as tag}
            <button class="chip" on:click={() => addTag(tag)} disabled={uploadBusy}>{tag}</button>
          {/each}
        </div>
      {/if}
    </label>

    {#if upYt}
      <label class="field">
        <span>YouTube privacy</span>
        <select bind:value={upPrivacy} disabled={uploadBusy}>
          <option value="public">Public</option>
          <option value="unlisted">Unlisted</option>
          <option value="private">Private</option>
        </select>
      </label>

      <label class="field check">
        <input type="checkbox" bind:checked={showYtOverride} disabled={uploadBusy} />
        <span>Override YouTube title</span>
      </label>
      {#if showYtOverride}
        <input bind:value={ytTitleOverride} maxlength="100" placeholder="YouTube-only title" disabled={uploadBusy} />
      {/if}
    {/if}

    {#if upTt}
      <label class="field check">
        <input type="checkbox" bind:checked={ttDraft} disabled={uploadBusy} />
        <span>Save as TikTok draft (instead of posting)</span>
      </label>
      <small class="hint">
        {ttDraft
          ? 'The video lands in your TikTok drafts — finalize it in the TikTok app.'
          : 'Posts immediately and publicly once the upload finishes.'}
      </small>

      <label class="field check">
        <input type="checkbox" bind:checked={showTtOverride} disabled={uploadBusy} />
        <span>Override TikTok description</span>
      </label>
      {#if showTtOverride}
        <textarea bind:value={ttDescOverride} rows="2" placeholder="TikTok-only description" disabled={uploadBusy} />
      {/if}
    {/if}

    {#if Object.keys(uploadStatus).length}
      <div class="statuses">
        {#each Object.entries(uploadStatus) as [p, st]}
          <div class="statusline {st.ok ? 'ok' : 'fail'}">
            {p}: {st.ok ? (st.url || 'posted') : st.error}
          </div>
        {/each}
      </div>
    {/if}

    <button class="primary" on:click={upload} disabled={uploadBusy || upCount === 0 || !hasClip}>
      {uploadBusy ? 'Uploading…' : `Upload to ${upCount || 0} platform${upCount === 1 ? '' : 's'}`}
    </button>
  </div>
</section>

<style>
  .panel {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 18px;
    display: flex;
    flex-direction: column;
    gap: 18px;
    max-width: 720px;
  }
  header h2 {
    margin: 0;
    font-size: 15px;
    letter-spacing: 0.02em;
    text-transform: uppercase;
    color: var(--muted);
  }
  .sub {
    margin: 4px 0 0;
    font-size: 12px;
    color: var(--muted);
    line-height: 1.4;
  }
  .group {
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .field {
    display: flex;
    flex-direction: column;
    gap: 6px;
    font-size: 13px;
    color: var(--text);
  }
  .field > span {
    display: flex;
    justify-content: space-between;
    gap: 8px;
  }
  .field.check {
    flex-direction: row;
    align-items: center;
    gap: 9px;
  }
  .field.check input {
    width: auto;
    accent-color: var(--accent);
  }
  .sizerow {
    display: flex;
    gap: 10px;
    align-items: center;
  }
  .sizerow input[type='range'] {
    flex: 1;
  }
  .sizenumber {
    width: 84px;
    flex: none;
  }
  .dropzone {
    border: 1.5px dashed var(--border);
    border-radius: 8px;
    padding: 10px;
    font-size: 12px;
    color: var(--muted);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    cursor: pointer;
  }
  .dropzone.over {
    border-color: var(--accent, #7dd3fc);
    background: rgba(125, 211, 252, 0.08);
  }
  .dropzone .ovname {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--text);
  }
  .hint {
    font-size: 11px;
    color: var(--muted);
    line-height: 1.35;
    margin-top: -8px;
  }
  .chips {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 8px;
  }
  .chip {
    width: auto;
    padding: 3px 10px;
    border-radius: 999px;
    background: var(--panel-2);
    border: 1px solid var(--border);
    color: var(--text);
    font-size: 11px;
    cursor: pointer;
  }
  .chip:hover {
    border-color: var(--accent);
  }
  .small {
    width: auto;
    margin-top: 6px;
    font-size: 12px;
  }
  input,
  select {
    width: 100%;
    background: var(--panel-2);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 9px;
    padding: 8px 10px;
    outline: none;
  }
  input:focus,
  select:focus {
    border-color: var(--accent-2);
  }
  input[type='checkbox'] {
    padding: 0;
  }
  .actions {
    display: flex;
    gap: 10px;
  }
  button {
    border-radius: 9px;
    padding: 9px 14px;
    border: 1px solid var(--border);
    cursor: pointer;
    font-weight: 600;
    font-size: 13px;
  }
  button:disabled {
    opacity: 0.55;
    cursor: not-allowed;
  }
  .primary {
    background: linear-gradient(180deg, #2dd4bf, #14b8a6);
    color: #04231f;
    border-color: transparent;
  }
  .result {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .result h3 {
    margin: 0;
    font-size: 13px;
    font-weight: 600;
    color: var(--accent);
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  video {
    width: 100%;
    border-radius: 10px;
    border: 1px solid var(--border);
    background: #000;
  }
  .uploadbox {
    border-top: 1px solid var(--border);
    padding-top: 16px;
  }
  .uploadbox h3 {
    margin: 0;
    font-size: 13px;
    font-weight: 600;
    color: var(--accent);
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  .plat {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .sessrow {
    display: flex;
    gap: 8px;
  }
  .small {
    padding: 6px 10px;
    font-size: 12px;
  }
  .statuses {
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .statusline {
    font-size: 12px;
    line-height: 1.4;
  }
  .statusline.ok {
    color: var(--accent);
  }
  .statusline.fail {
    color: #f87171;
  }
  textarea {
    width: 100%;
    background: var(--panel-2);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 9px;
    padding: 8px 10px;
    outline: none;
    font: inherit;
    resize: vertical;
  }
  textarea:focus {
    border-color: var(--accent-2);
  }
</style>
