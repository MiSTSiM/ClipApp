<script>
  import CropEditor from './CropEditor.svelte';

  export let preview = null;
  export let frame = null;
  export let frameWidth = 0;
  export let frameHeight = 0;
  export let settings = {};
  export let busy = false;
</script>

<section class="panel">
  <header class="head">
    <h2>Layout preview</h2>
    {#if frame && frameWidth > 0}
      <span class="hint">drag inside to move · handles to resize</span>
    {:else if preview}
      <a href={preview} target="_blank" rel="noreferrer">Open full size</a>
    {/if}
  </header>

  {#if frame && frameWidth > 0}
    <CropEditor
      {frame}
      {frameWidth}
      {frameHeight}
      {settings}
      disabled={busy}
      on:change
    />
  {:else}
    <div class="placeholder"><span>Process a clip to see the crop boxes</span></div>
  {/if}

  <p class="legend">
    <span class="dot chat"></span> chat crop (top panel)
    <span class="dot game"></span> gameplay crop (bottom panel)
  </p>

  {#if preview}
    <a class="labeled" href={preview} target="_blank" rel="noreferrer">
      Open labeled preview
    </a>
  {/if}
</section>

<style>
  .panel {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 10px;
    min-width: 0;
  }
  .head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 10px;
  }
  .head h2 {
    margin: 0;
    font-size: 13px;
    font-weight: 600;
    color: var(--accent);
    letter-spacing: 0.04em;
    text-transform: uppercase;
  }
  .head a,
  .labeled {
    font-size: 12px;
  }
  .hint {
    font-size: 11px;
    color: var(--muted);
    text-align: right;
  }
  .placeholder {
    display: flex;
    align-items: center;
    justify-content: center;
    min-height: 140px;
    border: 1px dashed var(--border);
    border-radius: 10px;
    color: var(--muted);
    font-size: 13px;
  }
  .legend {
    margin: 0;
    font-size: 12px;
    color: var(--muted);
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .dot {
    width: 9px;
    height: 9px;
    border-radius: 50%;
    display: inline-block;
  }
  .dot.chat {
    background: #ffd600;
    margin-left: 6px;
  }
  .dot.game {
    background: #00e676;
    margin-left: 12px;
  }
  .labeled {
    align-self: flex-start;
  }
</style>
