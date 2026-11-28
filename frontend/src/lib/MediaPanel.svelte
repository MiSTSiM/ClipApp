<script>
  import { createEventDispatcher } from 'svelte';
  import TimelineEditor from './TimelineEditor.svelte';

  const dispatch = createEventDispatcher();
  export let horizontal = null;
  export let vertical = null;
  export let rendered = false;
  export let settings = {};
  export let duration = 0;
  export let segments = null;
  export let autoSegments = null;
  export let waveform = [];
  export let voiceProbs = [];
  export let busy = false;

  let tab = 'vertical';
</script>

<section class="panel">
  <header>
    <h2>Output</h2>
    <div class="tabs">
      <button class:active={tab === 'vertical'} on:click={() => (tab = 'vertical')}>9:16</button>
      <button class:active={tab === 'horizontal'} on:click={() => (tab = 'horizontal')}>16:9</button>
    </div>
  </header>

  <div class="player">
    {#if tab === 'vertical'}
      {#if vertical}
        <!-- svelte-ignore a11y-media-has-caption -->
        <video src={vertical} controls playsinline preload="metadata"></video>
      {:else}
        <div class="placeholder"><span>Vertical render appears here</span></div>
      {/if}
    {:else}
      {#if horizontal}
        <!-- svelte-ignore a11y-media-has-caption -->
        <video src={horizontal} controls playsinline preload="metadata"></video>
      {:else}
        <div class="placeholder"><span>Horizontal render appears here</span></div>
      {/if}
    {/if}
  </div>

  <div class="trim">
    <TimelineEditor
      {duration}
      {segments}
      {autoSegments}
      {waveform}
      {voiceProbs}
      appliedThreshold={settings?.vad_threshold ?? 0.5}
      {settings}
      disabled={busy}
      on:change={(e) => dispatch('segments', e.detail)}
      on:thresholdApplied={(e) => dispatch('thresholdApplied', e.detail)}
    />
  </div>

  <div class="downloads">
    <a class="dl" class:disabled={!horizontal} href={horizontal || '#'} download>Download 16:9</a>
    <a class="dl" class:disabled={!vertical} href={vertical || '#'} download>Download 9:16</a>
    {#if rendered}<span class="ok">rendered</span>{/if}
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
    gap: 16px;
    min-width: 0;
  }
  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }
  header h2 {
    margin: 0;
    font-size: 15px;
    letter-spacing: 0.02em;
    text-transform: uppercase;
    color: var(--muted);
  }
  .tabs {
    display: flex;
    background: var(--panel-2);
    border: 1px solid var(--border);
    border-radius: 999px;
    padding: 3px;
    gap: 3px;
  }
  .tabs button {
    background: transparent;
    border: 0;
    color: var(--muted);
    padding: 5px 12px;
    border-radius: 999px;
    cursor: pointer;
    font-size: 12px;
    font-weight: 600;
  }
  .tabs button.active {
    background: var(--accent);
    color: #04231f;
  }
  .player {
    background: #05080b;
    border: 1px solid var(--border);
    border-radius: 12px;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 10px;
    min-height: 360px;
  }
  .player video {
    max-width: 100%;
    max-height: 60vh;
    border-radius: 8px;
    background: #000;
  }
  .placeholder {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 100%;
    min-height: 320px;
    border: 1px dashed var(--border);
    border-radius: 10px;
    color: var(--muted);
    font-size: 13px;
  }
  .downloads {
    display: flex;
    align-items: center;
    gap: 10px;
  }
  .dl {
    display: inline-block;
    padding: 8px 14px;
    border-radius: 9px;
    border: 1px solid var(--border);
    color: var(--text);
    text-decoration: none;
    font-size: 13px;
    font-weight: 600;
  }
  .dl:hover {
    border-color: var(--accent-2);
  }
  .dl.disabled {
    opacity: 0.45;
    pointer-events: none;
  }
  .ok {
    font-size: 12px;
    color: var(--accent);
    margin-left: auto;
  }
</style>
