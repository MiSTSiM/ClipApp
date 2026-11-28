<script>
  import { createEventDispatcher } from 'svelte';
  import { saveDefaults, calibrateSilence } from './api.js';

  export let settings = {};
  export let busy = false;
  export let saving = false;   // true while the parent's save request runs

  const dispatch = createEventDispatcher();

  let draft = {};
  let defaultsSaved = false;

  // Resync the draft only when the parent hands us a NEW settings object.
  // A plain `$: draft = { ...settings }` rebuilds the draft on every internal
  // invalidation of the prop (Svelte 4 emits a prop invalidation from each
  // bind:value handler), which wiped user edits and made the panel read-only.
  let lastSync;
  $: if (settings !== lastSync) {
    lastSync = settings;
    draft = { ...settings };
  }

  const modes = [
    { value: 'speech', label: 'Speech (Silero VAD)' },
    { value: 'db', label: 'dB threshold (ffmpeg)' }
  ];

  const qualities = [
    { value: 'standard', label: 'Standard — full quality (CRF 18)' },
    { value: 'draft', label: 'Draft — fast low-res review (CRF 28)' }
  ];

  function save() {
    // vod_pad is owned by the VOD finder screen (it debounce-saves its own
    // choice); the panel's draft snapshot may be stale, so never ship it.
    const { vod_pad, ...rest } = draft;
    dispatch('save', rest);
    defaultsSaved = false;
    // Tactile feedback even if the request is instant: flip to Saved ✓.
    savedFlash = true;
    clearTimeout(savedFlashTimer);
    savedFlashTimer = setTimeout(() => (savedFlash = false), 1500);
  }
  let savedFlash = false;
  let savedFlashTimer;

  async function saveAsDefaults() {
    try {
      await saveDefaults({ ...draft });
      defaultsSaved = true;
      setTimeout(() => (defaultsSaved = false), 2500);
    } catch (e) {
      dispatch('error', { message: `Could not save defaults: ${e.message || e}` });
    }
  }

  let calibrating = false;
  let calibMsg = '';
  let calibOk = false;

  async function calibrate() {
    if (calibrating) return;
    calibrating = true;
    calibMsg = '';
    try {
      const r = await calibrateSilence();
      if (r.ok) {
        calibOk = true;
        calibMsg = `threshold ${r.threshold}`;
        draft = { ...draft, vad_threshold: r.threshold };
      } else {
        calibOk = false;
        calibMsg = r.error || 'failed';
      }
    } catch (e) {
      calibOk = false;
      calibMsg = e.message || String(e);
    } finally {
      calibrating = false;
      setTimeout(() => (calibMsg = ''), 6000);
    }
  }

  function reset() {
    dispatch('reset');
  }

  function num(value, fallback = 0) {
    const n = Number(value);
    return Number.isFinite(n) ? n : fallback;
  }
  // Same mapping as the backend (clipapp.sensitivity_to_threshold) so the
  // two controls always agree.
  function sensToThr(s) {
    return Math.round((0.85 - (Math.max(0, Math.min(100, Number(s) || 0)) / 100) * 0.7) * 1000) / 1000;
  }
  function thrToSens(t) {
    const v = Math.max(0.15, Math.min(0.85, Number(t) || 0.5));
    return Math.round(((0.85 - v) / 0.7) * 100);
  }
</script>

<section class="panel">
  <header>
    <h2>Settings</h2>
    <p class="sub">Detected layout and trim behaviour. Changes update the preview immediately.</p>
  </header>

  <div class="group">
    <h3>Trim</h3>

    <label class="field">
      <span>Silence mode</span>
      <select bind:value={draft.silence_mode} disabled={busy}>
        {#each modes as m}
          <option value={m.value}>{m.label}</option>
        {/each}
      </select>
    </label>

    {#if draft.silence_mode === 'db'}
      <label class="field">
        <span>dB floor</span>
        <input bind:value={draft.threshold} placeholder="-15dB" disabled={busy} />
      </label>

      <label class="field">
        <span>Min silence (s)</span>
        <input
          type="number"
          min="0.1"
          max="5"
          step="0.1"
          bind:value={draft.db_min_silence_s}
          disabled={busy}
        />
      </label>
    {:else}
      <label class="field">
        <span>Speech detector</span>
        <select bind:value={draft.vad_engine} disabled={busy}>
          <option value="silero">Silero (fast, default)</option>
          <option value="ina">inaSpeechSegmenter (CNN, slower)</option>
        </select>
      </label>

      <label class="field">
        <span>Sensitivity <em>{num(draft.silence_sensitivity, 50)}</em></span>
        <input
          type="range"
          min="0"
          max="100"
          step="5"
          bind:value={draft.silence_sensitivity}
          on:input={() => { draft = { ...draft, vad_threshold: sensToThr(draft.silence_sensitivity) }; }}
          disabled={busy}
        />
        <small>Higher = keep more speech (lower threshold). Drives the VAD threshold below — the two always move together.</small>
      </label>

      <label class="field">
        <span>VAD threshold <em>{num(draft.vad_threshold, 0.5).toFixed(2)}</em></span>
        <input
          type="range"
          min="0.1"
          max="0.9"
          step="0.05"
          bind:value={draft.vad_threshold}
          on:input={() => { draft = { ...draft, silence_sensitivity: thrToSens(draft.vad_threshold) }; }}
          disabled={busy}
        />
        <small>
          <button type="button" class="mini" disabled={busy || calibrating}
            on:click={calibrate}>
            {calibrating ? 'Calibrating…' : 'Auto-calibrate'}
          </button>
          {#if calibMsg}<span class:err={!calibOk}>{calibMsg}</span>{/if}
        </small>
      </label>

      <label class="field">
        <span>Min silence (ms)</span>
        <input
          type="number"
          min="50"
          max="2000"
          step="10"
          bind:value={draft.vad_min_silence_ms}
          disabled={busy}
        />
      </label>

      <label class="field">
        <span>Head pad (s)</span>
        <input type="number" min="0" max="0.5" step="0.02"
          bind:value={draft.silence_head_pad} disabled={busy} />
        <small>Kept before each speech start (avoids clipped first syllables).</small>
      </label>

      <label class="field">
        <span>Tail pad (s)</span>
        <input type="number" min="0" max="0.5" step="0.02"
          bind:value={draft.silence_tail_pad} disabled={busy} />
      </label>

      <label class="field">
        <span>Merge gap (s)</span>
        <input type="number" min="0.1" max="2" step="0.1"
          bind:value={draft.silence_merge_gap} disabled={busy} />
        <small>Speech windows closer than this stay in one box.</small>
      </label>
    {/if}

    <label class="field">
      <span>Silence margin</span>
      <input bind:value={draft.silence_margin} placeholder="0.6s or 0.2s,0.6s" disabled={busy} />
    </label>

    <label class="field">
      <span>Video start (s) <em>{num(draft.video_start, 0).toFixed(2)}</em></span>
      <input type="number" min="0" step="0.1" bind:value={draft.video_start} disabled={busy} />
      <small>Trim the beginning (0 = start). Also draggable on the timeline.</small>
    </label>

    <label class="field">
      <span>Video end (s) <em>{num(draft.video_end, 0) > 0 ? num(draft.video_end, 0).toFixed(2) : 'end'}</em></span>
      <input type="number" min="0" step="0.1" bind:value={draft.video_end} disabled={busy} />
      <small>Trim the end (0 = full duration). Also draggable on the timeline.</small>
    </label>
  </div>

  <div class="group">
    <h3>Render</h3>

    <div class="subgroup">
      <label class="field">
        <span>Quality</span>
        <select bind:value={draft.quality} disabled={busy}>
          {#each qualities as q}
            <option value={q.value}>{q.label}</option>
          {/each}
        </select>
        <small>
          Draft renders a fast 720p-class review copy; switch back to Standard
          and Re-Render to produce the full-quality final.
        </small>
      </label>
    </div>

    <div class="subgroup">
      <label class="check">
        <input type="checkbox" bind:checked={draft.loudnorm_enabled} disabled={busy} />
        <span>Normalize loudness (-14 LUFS)</span>
      </label>
      <small class="hint">Evens out volume across clips (slower encodes). Off = original audio as-is.</small>
    </div>

    <div class="subgroup">
      <label class="check">
        <input type="checkbox" bind:checked={draft.use_gpu} disabled={busy} />
        <span>Use GPU encoding (NVENC)</span>
      </label>
      <small class="hint">NVIDIA-only; falls back to CPU automatically when unavailable.</small>
    </div>
  </div>

  <div class="group">
    <h3>Framing</h3>

    <label class="field">
      <span>Chat crop <code>w:h:x:y</code></span>
      <input bind:value={draft.chat_crop} placeholder="464:480:0:600" disabled={busy} />
      <small>Drag the yellow box in the preview, or type exact pixels here.</small>
    </label>

    <label class="field">
      <span>
        Gameplay crop <code>w:h:x:y</code>
        <em>{draft.gameplay_crop ? 'custom' : 'auto'}</em>
      </span>
      <input
        bind:value={draft.gameplay_crop}
        placeholder="auto — drag the green box"
        disabled={busy}
      />
      <small>Empty = auto-centered from zoom + left edge. Dragging the green box fills this in.</small>
    </label>

    <label class="field">
      <span>Gameplay zoom <em>{num(draft.gameplay_zoom, 1.25).toFixed(2)}×</em></span>
      <input
        type="range"
        min="1"
        max="2"
        step="0.05"
        bind:value={draft.gameplay_zoom}
        on:input={() => (draft.gameplay_crop = '')}
        disabled={busy}
      />
    </label>

    <label class="field">
      <span>
        Gameplay left edge
        <em>{Math.round(num(draft.gameplay_x0, 0) * 100)}%</em>
      </span>
      <input
        type="range"
        min="0"
        max="0.5"
        step="0.005"
        bind:value={draft.gameplay_x0}
        on:input={() => (draft.gameplay_crop = '')}
        disabled={busy}
      />
      <small>
        0% = game fills the frame; ~24% = solid chat panel on the left, game on the right.
        Moving either slider returns the gameplay box to auto.
      </small>
    </label>

    <label class="field check">
      <input type="checkbox" bind:checked={draft.gameplay_only} disabled={busy} />
      <span>Gameplay only — drop the chat panel</span>
    </label>
    <small class="hint">
      Vertical output becomes gameplay filling the whole 1080×1920 frame.
      Titles/captions still render at the usual seam position.
    </small>
  </div>

  <div class="actions">
    <button class="primary" class:flash={saving || savedFlash} on:click={save} disabled={busy || saving}>
    {saving ? 'Saving…' : savedFlash ? 'Saved ✓' : 'Save settings'}
  </button>
    <button class="ghost" on:click={saveAsDefaults} disabled={busy}>
      {defaultsSaved ? 'Saved ✓' : 'Save as defaults'}
    </button>
    <button class="ghost" on:click={reset} disabled={busy}>Reset to defaults</button>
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
  }
  .group {
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .group h3 {
    margin: 0;
    font-size: 13px;
    font-weight: 600;
    color: var(--accent);
    letter-spacing: 0.04em;
    text-transform: uppercase;
  }
  .subgroup {
    border: 1px solid var(--border, rgba(255, 255, 255, 0.08));
    border-radius: 10px;
    padding: 10px 12px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .field {
    display: flex;
    flex-direction: column;
    gap: 6px;
    font-size: 13px;
    color: var(--text);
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
  .hint {
    font-size: 11px;
    color: var(--muted);
    line-height: 1.35;
    margin-top: -8px;
  }
  .field > span {
    display: flex;
    justify-content: space-between;
    gap: 8px;
  }
  .field em {
    font-style: normal;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .field small {
    font-size: 11px;
    color: var(--muted);
    line-height: 1.35;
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
  input[type='range'] {
    padding: 0;
    accent-color: var(--accent);
  }
  code {
    background: var(--panel-2);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 0 5px;
    font-size: 12px;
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
  .primary:active:not(:disabled) {
    transform: translateY(1px);
    filter: brightness(0.92);
  }
  .ghost:active:not(:disabled) {
    transform: translateY(1px);
    filter: brightness(1.15);
  }
  button.primary.flash,
  button.ghost.flash {
    background: linear-gradient(180deg, #34d399, #10b981);
    color: #03291c;
  }
  .ghost {
    background: transparent;
    color: var(--text);
  }
  .ghost:hover:not(:disabled) {
    border-color: var(--accent-2);
  }
</style>
