<script>
  import { createEventDispatcher } from 'svelte';

  export let log = [];
  export let busy = false;
  export let disabled = false;

  const dispatch = createEventDispatcher();
  let text = '';

  function send() {
    const value = text.trim();
    if (!value || busy || disabled) return;
    text = '';
    dispatch('send', value);
  }

  function onKeydown(e) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  }
</script>

<section class="panel">
  <header>
    <h2>Plain-English control</h2>
    <p class="sub">Tell the local model how to change settings (e.g. "zoom the gameplay in a bit").</p>
  </header>

  <div class="log">
    {#if log.length === 0}
      <p class="empty">No messages yet.</p>
    {/if}
    {#each log as entry}
      <div class="msg" class:user={entry.role === 'user'} class:error={entry.error}>
        <span class="who">{entry.role === 'user' ? 'You' : 'Assistant'}</span>
        <p>{entry.text}</p>
      </div>
    {/each}
    {#if busy}
      <div class="msg assistant thinking"><span class="who">Assistant</span><p>Thinking…</p></div>
    {/if}
  </div>

  <div class="composer">
    <textarea
      bind:value={text}
      on:keydown={onKeydown}
      placeholder={disabled ? 'Process a clip first…' : 'e.g. make the chat crop a little taller'}
      rows="2"
      disabled={busy || disabled}
    ></textarea>
    <button class="primary" on:click={send} disabled={busy || disabled || !text.trim()}>Send</button>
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
    gap: 14px;
    min-height: 240px;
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
  .log {
    flex: 1;
    overflow-y: auto;
    max-height: 340px;
    display: flex;
    flex-direction: column;
    gap: 10px;
    padding-right: 4px;
  }
  .empty {
    color: var(--muted);
    font-size: 13px;
    margin: 0;
  }
  .msg {
    background: var(--panel-2);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 9px 11px;
  }
  .msg.user {
    border-color: #1c3b52;
    background: #0e1b24;
  }
  .msg.error {
    border-color: #52201c;
    background: #240e0e;
  }
  .who {
    font-size: 10px;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--muted);
  }
  .msg p {
    margin: 3px 0 0;
    font-size: 13px;
    line-height: 1.45;
    white-space: pre-wrap;
  }
  .composer {
    display: flex;
    gap: 10px;
    align-items: flex-end;
  }
  textarea {
    flex: 1;
    resize: vertical;
    min-height: 44px;
    background: var(--panel-2);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 9px 11px;
    outline: none;
  }
  textarea:focus {
    border-color: var(--accent-2);
  }
  .primary {
    background: linear-gradient(180deg, #2dd4bf, #14b8a6);
    color: #04231f;
    border: 1px solid transparent;
    border-radius: 9px;
    padding: 9px 16px;
    font-weight: 600;
    cursor: pointer;
  }
  .primary:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
</style>
