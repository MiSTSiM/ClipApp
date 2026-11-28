<script>
  import { createEventDispatcher, onMount } from 'svelte';
  import { getLibrary, loadLibrary } from './api.js';

  export let busy = false;
  export let refreshKey = 0;

  const dispatch = createEventDispatcher();
  let items = [];
  let loading = false;
  let loadingIdx = null;

  async function refresh() {
    loading = true;
    try {
      const r = await getLibrary();
      items = r.items || [];
    } catch {
      items = [];
    } finally {
      loading = false;
    }
  }

  onMount(refresh);
  $: refreshKey, refresh();

  function whenTs(ts) {
    try {
      const d = new Date(ts * 1000);
      return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) +
        ' ' + d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
    } catch {
      return '';
    }
  }

  function shortUrl(u) {
    if (!u) return 'unknown source';
    return u.replace(/^https?:\/\/(www\.)?/, '').slice(0, 42);
  }

  async function open(idx) {
    if (busy || loadingIdx !== null) return;
    loadingIdx = idx;
    try {
      const r = await loadLibrary(idx);
      if (r.ok) dispatch('load', { url: r.url, settings: r.settings });
      else dispatch('error', { message: r.error || 'Could not load that clip.' });
    } catch (e) {
      dispatch('error', { message: e.message || String(e) });
    } finally {
      loadingIdx = null;
    }
  }

  function fmtStatus(s) {
    return (s || '').split('|')[0].trim();
  }
</script>

{#if items.length}
  <section class="lib">
    <h3>Recent clips</h3>
    <div class="strip">
      {#each items as it (it.index)}
        <button
          class="card"
          class:gone={!it.available}
          disabled={busy || !it.available || loadingIdx !== null}
          title={it.available ? 'Restore this clip and its settings' : 'Source file no longer on disk'}
          on:click={() => open(it.index)}
        >
          <span class="card-top">
            <span class="cstatus">{fmtStatus(it.status)}</span>
          </span>
          <span class="curl">{shortUrl(it.url)}</span>
          <span class="cts">{whenTs(it.ts)}</span>
          {#if loadingIdx === it.index}<span class="cload">loading…</span>{/if}
        </button>
      {/each}
    </div>
  </section>
{/if}

<style>
  .lib {
    margin: 14px 0 0;
  }
  .lib h3 {
    margin: 0 0 8px;
    font-size: 13px;
    color: var(--muted);
  }
  .strip {
    display: flex;
    gap: 8px;
    overflow-x: auto;
    padding-bottom: 6px;
  }
  .card {
    flex: 0 0 auto;
    width: 190px;
    text-align: left;
    background: var(--panel-2, rgba(255, 255, 255, 0.04));
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 8px 10px;
    display: flex;
    flex-direction: column;
    gap: 3px;
    cursor: pointer;
  }
  .card:hover:not(:disabled) {
    border-color: var(--accent, #38bdf8);
  }
  .card:disabled {
    opacity: 0.55;
    cursor: default;
  }
  .card.gone {
    opacity: 0.35;
  }
  .cstatus {
    font-size: 11px;
    color: var(--text);
    overflow: hidden;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    text-overflow: ellipsis;
    word-break: break-word;
    max-width: 100%;
    min-height: 26px;
  }
  .curl {
    font-size: 11px;
    color: var(--muted);
    overflow: hidden;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    text-overflow: ellipsis;
    word-break: break-all;
  }
  .cts {
    font-size: 10.5px;
    color: var(--muted);
    opacity: 0.7;
  }
  .cload {
    font-size: 11px;
    color: var(--accent, #38bdf8);
  }
</style>
