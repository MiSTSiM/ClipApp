<script>
  import { createEventDispatcher } from 'svelte';

  export let frame = null;
  export let frameWidth = 0;
  export let frameHeight = 0;
  export let settings = {};
  export let disabled = false;

  const dispatch = createEventDispatcher();
  const MIN_PX = 64;
  const HANDLES = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'];

  let stage = null;
  let drag = null;
  let active = null;
  let chat = null;
  let game = null;

  const clamp = (value, lo, hi) => Math.min(hi, Math.max(lo, value));
  const even = (n) => n - (n % 2);

  function parseCrop(value, W, H) {
    if (typeof value !== 'string') return null;
    const parts = value.split(':').map(Number);
    if (parts.length !== 4 || parts.some((n) => !Number.isFinite(n))) return null;
    let [w, h, x, y] = parts;
    w = clamp(even(w), MIN_PX, W);
    h = clamp(even(h), MIN_PX, H);
    x = clamp(Math.round(x), 0, W - w);
    y = clamp(Math.round(y), 0, H - h);
    return { w, h, x, y };
  }

  // Mirrors gameplay_crop_box() in clipapp.py so the auto box matches exactly.
  function resolveGameplay(s, W, H) {
    const explicit = parseCrop(s.gameplay_crop, W, H);
    if (explicit) return explicit;
    const zoom = Math.max(1, Number(s.gameplay_zoom) || 1.25);
    const x0 = clamp(Number(s.gameplay_x0) || 0, 0, 0.95);
    const regX0 = Math.min(Math.round(x0 * W), W - 2);
    const regW = W - regX0;
    let w = clamp(Math.round(regW / zoom), MIN_PX, regW);
    let h = clamp(Math.round(H / zoom), MIN_PX, H);
    w = even(w);
    h = even(h);
    const cx = regX0 + regW / 2;
    const cy = H / 2;
    const x = clamp(Math.round(cx - w / 2), regX0, Math.max(regX0, W - w));
    const y = clamp(Math.round(cy - h / 2), 0, Math.max(0, H - h));
    return { w, h, x, y };
  }

  $: if (frameWidth > 0 && frameHeight > 0 && !drag) {
    chat = parseCrop(settings.chat_crop, frameWidth, frameHeight);
    game = resolveGameplay(settings, frameWidth, frameHeight);
  }

  function framePoint(event) {
    const rect = stage.getBoundingClientRect();
    return {
      x: ((event.clientX - rect.left) / rect.width) * frameWidth,
      y: ((event.clientY - rect.top) / rect.height) * frameHeight
    };
  }

  function startDrag(event, target, mode) {
    if (disabled || !chat || !game) return;
    event.preventDefault();
    const p = framePoint(event);
    const box = target === 'chat' ? chat : game;
    drag = { target, mode, startX: p.x, startY: p.y, box: { ...box } };
    active = target;
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {
      /* pointer capture is best-effort */
    }
  }

  function onPointerMove(event) {
    if (!drag) return;
    const p = framePoint(event);
    const dx = p.x - drag.startX;
    const dy = p.y - drag.startY;
    const start = drag.box;
    let next;

    if (drag.mode === 'move') {
      next = {
        w: start.w,
        h: start.h,
        x: clamp(Math.round(start.x + dx), 0, frameWidth - start.w),
        y: clamp(Math.round(start.y + dy), 0, frameHeight - start.h)
      };
    } else {
      let { x, y, w, h } = start;
      if (drag.mode.includes('e')) {
        w = clamp(Math.round(w + dx), MIN_PX, frameWidth - x);
      }
      if (drag.mode.includes('s')) {
        h = clamp(Math.round(h + dy), MIN_PX, frameHeight - y);
      }
      if (drag.mode.includes('w')) {
        const nx = clamp(Math.round(x + dx), 0, x + w - MIN_PX);
        w += x - nx;
        x = nx;
      }
      if (drag.mode.includes('n')) {
        const ny = clamp(Math.round(y + dy), 0, y + h - MIN_PX);
        h += y - ny;
        y = ny;
      }
      next = { w, h, x, y };
    }

    if (drag.target === 'chat') chat = next;
    else game = next;
  }

  function onPointerUp() {
    if (!drag) return;
    const target = drag.target;
    drag = null;
    active = null;

    const box = target === 'chat' ? chat : game;
    if (!box) return;
    const w = clamp(even(box.w), MIN_PX, frameWidth);
    const h = clamp(even(box.h), MIN_PX, frameHeight);
    const x = clamp(even(box.x), 0, frameWidth - w);
    const y = clamp(even(box.y), 0, frameHeight - h);
    const normalized = { w, h, x, y };
    if (target === 'chat') chat = normalized;
    else game = normalized;

    const crop = `${w}:${h}:${x}:${y}`;
    dispatch('change', target === 'chat' ? { chat_crop: crop } : { gameplay_crop: crop });
  }

  function styleFor(box) {
    if (!box) return '';
    return (
      `left:${(box.x / frameWidth) * 100}%;` +
      `top:${(box.y / frameHeight) * 100}%;` +
      `width:${(box.w / frameWidth) * 100}%;` +
      `height:${(box.h / frameHeight) * 100}%;`
    );
  }
</script>

<div
  class="stage"
  class:dragging={!!drag}
  class:disabled
  bind:this={stage}
  style={`aspect-ratio:${frameWidth} / ${frameHeight};`}
  on:pointermove={onPointerMove}
  on:pointerup={onPointerUp}
  on:pointercancel={onPointerUp}
>
  {#if frame}
    <img src={frame} alt="Source frame for crop editing" draggable="false" />
  {/if}

  {#if chat}
    <!-- svelte-ignore a11y-no-static-element-interactions -->
    <div
      class="box chat"
      class:active={active === 'chat'}
      style={styleFor(chat)}
      on:pointerdown={(e) => startDrag(e, 'chat', 'move')}
    >
      <span class="tag">CHAT {chat.w}×{chat.h}</span>
      {#each HANDLES as h}
        <button
          type="button"
          class={`handle ${h}`}
          aria-label={`Resize chat crop ${h}`}
          on:pointerdown|stopPropagation={(e) => startDrag(e, 'chat', h)}
        ></button>
      {/each}
    </div>
  {/if}

  {#if game}
    <!-- svelte-ignore a11y-no-static-element-interactions -->
    <div
      class="box game"
      class:active={active === 'game'}
      style={styleFor(game)}
      on:pointerdown={(e) => startDrag(e, 'game', 'move')}
    >
      <span class="tag">GAMEPLAY {game.w}×{game.h}</span>
      {#each HANDLES as h}
        <button
          type="button"
          class={`handle ${h}`}
          aria-label={`Resize gameplay crop ${h}`}
          on:pointerdown|stopPropagation={(e) => startDrag(e, 'game', h)}
        ></button>
      {/each}
    </div>
  {/if}
</div>

<style>
  .stage {
    position: relative;
    width: 100%;
    touch-action: none;
    user-select: none;
    cursor: crosshair;
    border-radius: 10px;
  }
  .stage.dragging {
    cursor: grabbing;
  }
  .stage img {
    display: block;
    width: 100%;
    height: 100%;
    border-radius: 10px;
    pointer-events: none;
  }
  .box {
    position: absolute;
    box-sizing: border-box;
    border: 2px solid;
    cursor: move;
    border-radius: 2px;
  }
  .box.chat {
    border-color: #ffd600;
    background: rgba(255, 214, 0, 0.07);
  }
  .box.game {
    border-color: #00e676;
    background: rgba(0, 230, 118, 0.05);
  }
  .box.active {
    box-shadow: inset 0 0 0 2px rgba(255, 255, 255, 0.18);
  }
  .stage.disabled .box,
  .stage.disabled .handle {
    pointer-events: none;
  }
  .tag {
    position: absolute;
    top: 3px;
    left: 3px;
    padding: 2px 6px;
    border-radius: 5px;
    background: rgba(0, 0, 0, 0.72);
    color: #fff;
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 0.03em;
    white-space: nowrap;
    pointer-events: none;
  }
  .handle {
    position: absolute;
    width: 12px;
    height: 12px;
    padding: 0;
    border: 1px solid rgba(0, 0, 0, 0.75);
    border-radius: 3px;
    background: #fff;
    transform: translate(-50%, -50%);
    touch-action: none;
    z-index: 2;
  }
  .box.chat .handle {
    background: #ffd600;
  }
  .box.game .handle {
    background: #00e676;
  }
  .handle.nw { left: 0; top: 0; cursor: nwse-resize; }
  .handle.n { left: 50%; top: 0; cursor: ns-resize; }
  .handle.ne { left: 100%; top: 0; cursor: nesw-resize; }
  .handle.e { left: 100%; top: 50%; cursor: ew-resize; }
  .handle.se { left: 100%; top: 100%; cursor: nwse-resize; }
  .handle.s { left: 50%; top: 100%; cursor: ns-resize; }
  .handle.sw { left: 0; top: 100%; cursor: nesw-resize; }
  .handle.w { left: 0; top: 50%; cursor: ew-resize; }
</style>
