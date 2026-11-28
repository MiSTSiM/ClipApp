<script>
  import { createEventDispatcher } from 'svelte';

  export let duration = 0;
  export let segments = null;       // kept sections (auto, or clamped effective)
  export let autoSegments = null;   // silence-detected sections, keeps gap boundaries stable
  export let waveform = [];         // loudness buckets 0..1 for shading
  export let settings = {};
  export let disabled = false;

  const dispatch = createEventDispatcher();
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const num = (v, fallback) => (Number.isFinite(Number(v)) ? Number(v) : fallback);
  const round = (v) => Math.round(v * 1000) / 1000;
  const EPS = 1e-6;
  const MIN = 0.1; // shortest keep-box in seconds

  let track = null;
  let boxes = [];                   // local kept regions (the crop boxes)
  let drag = null;                  // {kind:'trim'|'edge'|'cut', side, idx?}
  let dragOrigin = 0;
  let suppressClick = false;
  let trimStart = 0;
  let trimEnd = 0;
  let pendingTrim = null;
  let lastBoxKey = null;
  let cutMode = false;              // drag across a keep box to remove a section
  let cutRange = null;              // {start,end} preview while dragging
  let lastDuration = 0;

  // --- Threshold editor (DaVinci-style visual cut preview) ---
  export let voiceProbs = [];
  export let appliedThreshold = 0.5;   // the engine's current vad_threshold
  let thresholdMode = false;
  let threshold = 0.5;
  let threshHandle = null;
  let previewSegments = null;       // null = not previewing
  let serverPreview = [];           // engine-true boxes from /api/threshold_preview
  let previewTimer = null;
  let numInput = null;

  $: displayRanges = computeAboveRanges(voiceProbs, threshold, duration);

  function computeAboveRanges(probs, thr, dur) {
    if (!Array.isArray(probs) || probs.length < 2 || !(dur > 0)) return [];
    const ranges = [];
    let start = null;
    for (let i = 0; i < probs.length; i++) {
      const t = (i / (probs.length - 1)) * dur;
      if (probs[i] >= thr) {
        if (start === null) start = t;
      } else if (start !== null) {
        if (t - start > 0.05) ranges.push([start, t]);
        start = null;
      }
    }
    if (start !== null) ranges.push([start, dur]);
    return ranges;
  }

  // Engine-true preview: debounce server calls while dragging.
  $: threshold, thresholdMode, fetchServerPreview(threshold, thresholdMode);

  function fetchServerPreview(thr, mode) {
    if (!mode) return;
    if (previewTimer) clearTimeout(previewTimer);
    previewTimer = setTimeout(async () => {
      try {
        const r = await fetch('/api/threshold_preview', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ threshold: thr }),
        });
        const data = await r.json();
        if (data.ok) serverPreview = data.segments.map(([s, e]) => [s, e]);
      } catch { /* keep last good preview */ }
    }, 250);
  }

  function onThreshDown(e) {
    e.stopPropagation();
    e.preventDefault();
    const line = threshHandle && threshHandle.parentElement;
    if (!line) return;
    const move = (ev) => {
      const r = line.getBoundingClientRect();
      threshold = clamp(1 - (ev.clientY - r.top) / r.height, 0.05, 0.95);
    };
    const up = () => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', up);
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
  }

  function toggleThreshold() {
    thresholdMode = !thresholdMode;
    previewSegments = null;
    serverPreview = [];
    if (thresholdMode) {
      // start from the applied value so the line reflects reality
      threshold = clamp(Number(appliedThreshold) || 0.5, 0.05, 0.95);
    }
  }

  function commitNum() {
    const v = parseFloat(numInput && numInput.value);
    if (!Number.isNaN(v)) threshold = clamp(v / 100, 0.05, 0.95);
  }

  function applyThresholdPreview() {
    if (!previewSegments) return;
    // Payload must be the SETTINGS-DELTA OBJECT the app expects — a bare
    // array here would fail to persist manual_segments server-side.
    dispatch('change', { manual_segments: previewSegments });
    dispatch('thresholdApplied', threshold);   // let the app persist vad_threshold
    previewSegments = null;
    thresholdMode = false;
  }

  function cancelThresholdPreview() {
    previewSegments = null;
  }

  // Live preview from the SERVER's engine-true boxes (falls back to local
  // computation only until the first response arrives).
  $: if (thresholdMode && serverPreview.length) {
    const within = serverPreview
      .map(([s, e]) => [clamp(s, trimStart, trimEnd), clamp(e, trimStart, trimEnd)])
      .filter(([s, e]) => e - s > 0.02);
    previewSegments = within.length ? within : [];
  } else if (thresholdMode) {
    const ranges = displayRanges.filter(([s, e]) => e - s >= MIN);
    const within = ranges
      .map(([s, e]) => [clamp(s, trimStart, trimEnd), clamp(e, trimStart, trimEnd)])
      .filter(([s, e]) => e - s > 0.02);
    previewSegments = within.length ? within : [];
  }
  let previewCommitted = false;

  function norm(list) {
    if (!Array.isArray(list)) return [];
    return list
      .map((p) => [clamp(Number(p[0]), 0, duration), clamp(Number(p[1]), 0, duration)])
      .filter(([s, e]) => e - s > 0.02)
      .sort((a, b) => a[0] - b[0]);
  }

  function wholeRangeBox() {
    if (!(duration > 0)) return [];
    const s = clamp(trimStart, 0, duration);
    const e = clamp(trimEnd, s, duration);
    return e - s > 0.02 ? [[s, e]] : [];
  }

  // Crop boxes follow manual edits when present, otherwise the auto segments.
  // A null/empty segment list means "nothing removed", i.e. one box spanning
  // the whole trim range.
  $: {
    const m = Array.isArray(settings.manual_segments) ? settings.manual_segments : null;
    const detected = Array.isArray(segments) && segments.length ? segments : null;
    const source = previewSegments !== null ? previewSegments : (m || detected);
    const key = `${duration}|${JSON.stringify(previewSegments !== null ? ['p', previewSegments] : m ? ['m', m] : detected ? ['s', detected] : ['all', trimStart, trimEnd])}`;
    if (!drag && key !== lastBoxKey) {
      lastBoxKey = key;
      boxes = source ? norm(source) : wholeRangeBox();
    }
  }

  $: if (duration > 0 && !drag) {
    const s = clamp(num(settings.video_start, 0), 0, duration);
    const e0 = num(settings.video_end, 0);
    const e = e0 > 0 ? clamp(e0, 0, duration) : duration;
    if (pendingTrim) {
      if (Math.abs(pendingTrim.s - s) < 0.002 && Math.abs(pendingTrim.e - e) < 0.002) {
        pendingTrim = null;
        trimStart = s;
        trimEnd = Math.max(s, e);
      }
    } else {
      trimStart = s;
      trimEnd = Math.max(s + MIN, e);
    }
  }

  $: auto = norm(autoSegments);
  $: boundaries = buildBoundaries(auto, boxes, duration);
  $: gapBlocks = boundaries
    .slice(0, -1)
    .map((a, i) => [a, boundaries[i + 1]])
    .filter(([a, b]) => b - a > 0.02 && !isKeptAt((a + b) / 2));
  $: keptInRange = boxes.reduce(
    (sum, [s, e]) => sum + Math.max(0, Math.min(e, trimEnd) - Math.max(s, trimStart)),
    0
  );
  $: ticks = buildTicks(duration);
  $: isManual = Array.isArray(settings.manual_segments);
  $: if (duration > 0 && duration !== lastDuration) {
    // A new clip invalidates any half-finished cut.
    lastDuration = duration;
    cutMode = false;
    cutRange = null;
  }

  function buildBoundaries(a, b, dur) {
    if (!(dur > 0)) return [0, 1];
    const pts = [0, dur];
    for (const list of [a, b]) {
      for (const [s, e] of list) {
        if (s > EPS && s < dur - EPS) pts.push(s);
        if (e > EPS && e < dur - EPS) pts.push(e);
      }
    }
    pts.sort((x, y) => x - y);
    const out = [];
    for (const p of pts) {
      if (!out.length || p - out[out.length - 1] > 0.02) out.push(p);
    }
    return out.length >= 2 ? out : [0, dur];
  }

  function buildTicks(dur) {
    if (!(dur > 0)) return [];
    const steps = [1, 2, 5, 10, 15, 30, 60, 120, 300];
    const step = steps.find((s) => dur / s <= 7) || 600;
    const out = [];
    for (let t = 0; t <= dur + EPS; t += step) out.push(Math.min(round(t), round(dur)));
    if (out[out.length - 1] < round(dur) - 0.01) out.push(round(dur));
    return out;
  }

  function fmt(t) {
    const total = Math.max(0, t);
    const m = Math.floor(total / 60);
    const s = total - m * 60;
    return `${m}:${s.toFixed(1).padStart(4, '0')}`;
  }

  function isKeptAt(t) {
    return boxes.some(([s, e]) => t >= s - EPS && t <= e + EPS);
  }

  function merge(list) {
    const sorted = [...list].sort((x, y) => x[0] - y[0]);
    const out = [];
    for (const [s, e] of sorted) {
      const last = out[out.length - 1];
      if (last && s <= last[1] + 1e-4) last[1] = Math.max(last[1], e);
      else out.push([s, e]);
    }
    return out.filter(([s, e]) => e - s > 0.02);
  }

  function commit(next) {
    boxes = next;
    dispatch('change', {
      manual_segments: next.length
        ? next.map(([s, e]) => [round(s), round(e)])
        : null
    });
  }

  // Nearest silence boundary (auto-segment edge) within the snap radius.
  function snapTime(t, enabled) {
    if (!enabled || !Array.isArray(autoSegments)) return t;
    let best = t;
    let bestD = 0.15;
    for (const [s, e] of autoSegments) {
      for (const b of [s, e]) {
        const d = Math.abs(b - t);
        if (d < bestD) {
          bestD = d;
          best = b;
        }
      }
    }
    return best;
  }

  function onKeyDown(e) {
    if (disabled || !(duration > 0)) return;
    const tag = (e.target && e.target.tagName) || '';
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
    const fine = e.shiftKey ? 0.1 : 1.0;
    if (e.code === 'ArrowLeft') {
      nudgeSelected(-fine);
      e.preventDefault();
    } else if (e.code === 'ArrowRight') {
      nudgeSelected(fine);
      e.preventDefault();
    } else if (e.code === 'Space') {
      togglePlay();
      e.preventDefault();
    } else if (thresholdMode && (e.key === '[' || e.key === ']')) {
      threshold = clamp(threshold + (e.key === ']' ? 0.01 : -0.01), 0.05, 0.95);
      e.preventDefault();
    }
  }

  let selectedIdx = -1;
  let lastDownT = 0;
  let shiftHeld = false;

  function nudgeSelected(delta) {
    // Nudge the nearest box edge within 0.6s of its neighbor search; if none
    // is selected, pick the box whose range contains the last clicked time.
    let i = selectedIdx;
    if (i < 0 || !boxes[i]) return;
    const [bs, be] = boxes[i];
    const prevE = i > 0 ? boxes[i - 1][1] : 0;
    const nextS = i < boxes.length - 1 ? boxes[i + 1][0] : duration;
    let next = boxes.map((b) => [b[0], b[1]]);
    if (Math.abs(bs - lastDownT) < Math.abs(be - lastDownT)) {
      next[i] = [snapTime(clamp(bs + delta, prevE + (i > 0 ? 0.02 : 0), be - 0.2), !shiftHeld), be];
    } else {
      next[i] = [bs, snapTime(clamp(be + delta, bs + 0.2, Math.min(nextS - (i < boxes.length - 1 ? 0.02 : 0), duration)), !shiftHeld)];
    }
    boxes = next;
    commit(next);
  }

  function togglePlay() {
    const vid = document.querySelector('video');
    if (!vid) return;
    if (vid.paused) vid.play().catch(() => {});
    else vid.pause();
  }

  function addGap(a, b) {
    if (disabled || suppressClick || cutMode) return;
    const s = Math.max(a, trimStart);
    const e = Math.min(b, trimEnd);
    if (e - s < 0.05) return;
    commit(merge([...boxes, [s, e]]));
  }

  function cutBoxes(a, b) {
    a = clamp(a, trimStart, trimEnd);
    b = clamp(b, trimStart, trimEnd);
    if (b - a < 0.02) return;
    const next = [];
    for (const [s, e] of boxes) {
      const lo = Math.max(s, a);
      const hi = Math.min(e, b);
      if (hi - lo <= 0.02) {
        next.push([s, e]);
        continue;
      }
      // Keep whatever survives on either side of the cut.
      if (s < a - 0.02) next.push([s, Math.min(e, a)]);
      if (e > b + 0.02) next.push([Math.max(s, b), e]);
    }
    const cleaned = merge(next);
    // Never wipe out every keep-box; double-click is the explicit "remove box".
    if (!cleaned.length) return;
    const unchanged =
      cleaned.length === boxes.length &&
      cleaned.every(
        ([s, e], i) => Math.abs(s - boxes[i][0]) < 1e-6 && Math.abs(e - boxes[i][1]) < 1e-6
      );
    if (!unchanged) commit(cleaned);
  }

  function onBoxDown(e, idx) {
    if (disabled || !cutMode) return;
    e.preventDefault();
    e.stopPropagation();
    suppressClick = false;
    const t = clamp(tFromClientX(e.clientX), trimStart, trimEnd);
    drag = { kind: 'cut', idx, anchor: t };
    cutRange = { start: t, end: t };
  }

  function onBoxDblClick(idx) {
    if (cutMode) return;
    removeBox(idx);
  }

  function removeBox(idx) {
    if (disabled || suppressClick) return;
    // Keep at least one box: removing the last one would silently revert to
    // auto detection. "Auto" is the explicit way back.
    if (boxes.length <= 1) return;
    commit(boxes.filter((_, i) => i !== idx));
  }

  function resetAuto() {
    dispatch('change', { manual_segments: null });
  }

  function keepEverything() {
    if (disabled) return;
    commit(trimEnd - trimStart > 0.02 ? [[trimStart, trimEnd]] : []);
  }

  function tFromClientX(clientX) {
    if (!track || !(duration > 0)) return 0;
    const r = track.getBoundingClientRect();
    return clamp(((clientX - r.left) / r.width) * duration, 0, duration);
  }

  function onTrackDown(e) {
    if (disabled || !(duration > 0)) return;
    const r = track.getBoundingClientRect();
    const x = e.clientX - r.left;
    const y = e.clientY - r.top;
    const HIT = 12;
    suppressClick = false;
    if (y <= 24 && Math.abs(x - (trimStart / duration) * r.width) <= HIT) {
      drag = { kind: 'trim', side: 'start' };
      dragOrigin = trimStart;
    } else if (y <= 24 && Math.abs(x - (trimEnd / duration) * r.width) <= HIT) {
      drag = { kind: 'trim', side: 'end' };
      dragOrigin = trimEnd;
    } else {
      // Clicking the empty strip selects the box under the cursor for
      // keyboard nudging.
      const t = tFromClientX(e.clientX);
      lastDownT = t;
      selectedIdx = boxes.findIndex(([s, e2]) => t >= s && t <= e2);
      return;
    }
    e.preventDefault();
  }

  function onEdgeDown(e, idx, side) {
    if (disabled) return;
    e.preventDefault();
    suppressClick = false;
    selectedIdx = idx;
    lastDownT = side === 'left' ? boxes[idx][0] : boxes[idx][1];
    drag = { kind: 'edge', idx, side };
    dragOrigin = lastDownT;
  }

  function onWindowMove(e) {
    if (!drag) return;
    const t = tFromClientX(e.clientX);
    if (drag.kind === 'cut') {
      const c = clamp(t, trimStart, trimEnd);
      cutRange = {
        start: Math.min(drag.anchor, c),
        end: Math.max(drag.anchor, c)
      };
      return;
    }
    if (drag.kind === 'trim') {
      if (drag.side === 'start') trimStart = clamp(t, 0, trimEnd - MIN);
      else trimEnd = clamp(t, trimStart + MIN, duration);
      return;
    }
    const i = drag.idx;
    if (!boxes[i]) return;
    const [bs, be] = boxes[i];
    const prevE = i > 0 ? boxes[i - 1][1] : 0;
    const nextS = i < boxes.length - 1 ? boxes[i + 1][0] : duration;
    let next = boxes.map((b) => [b[0], b[1]]);
    if (drag.side === 'left') {
      const raw = clamp(t, Math.max(prevE + (i > 0 ? 0.02 : 0), 0), be - MIN);
      const ns = snapTime(raw, !e.shiftKey);
      lastDownT = ns;
      next[i] = [ns, be];
    } else {
      const raw = clamp(t, bs + MIN, Math.min(nextS - (i < boxes.length - 1 ? 0.02 : 0), duration));
      const ne = snapTime(raw, !e.shiftKey);
      lastDownT = ne;
      next[i] = [bs, ne];
    }
    boxes = next;
  }

  function onWindowUp() {
    if (!drag) return;
    const d = drag;
    drag = null;
    suppressClick = true;
    setTimeout(() => (suppressClick = false), 60);

    if (d.kind === 'cut') {
      const range = cutRange;
      cutRange = null;
      if (!range) return;
      let a = range.start;
      let b = range.end;
      if (b - a < 0.2) {
        // A plain click is a quick split: remove a small gap at that point.
        const mid = (a + b) / 2;
        a = mid - 0.1;
        b = mid + 0.1;
      }
      cutBoxes(a, b);
      return;
    }

    if (d.kind === 'trim') {
      const changed = d.side === 'start'
        ? Math.abs(trimStart - dragOrigin) > 1e-4
        : Math.abs(trimEnd - dragOrigin) > 1e-4;
      if (!changed) return;
      pendingTrim = { s: trimStart, e: trimEnd };
      if (d.side === 'start') dispatch('change', { video_start: round(trimStart) });
      else dispatch('change', { video_end: trimEnd >= duration - 0.05 ? 0 : round(trimEnd) });
      return;
    }

    if (!boxes[d.idx]) return;
    const now = d.side === 'left' ? boxes[d.idx][0] : boxes[d.idx][1];
    if (Math.abs(now - dragOrigin) > 1e-4) commit(boxes);
  }
</script>

<svelte:window
  on:pointermove={onWindowMove}
  on:pointerup={onWindowUp}
  on:pointercancel={onWindowUp}
  on:keydown={onKeyDown}
  on:keyup={(e) => (shiftHeld = e.shiftKey)}
/>

<div class="timeline" class:disabled class:dragging={!!drag}>
  <div class="head">
    <span class="title">Timeline</span>
    <span class="meta">
      {#if duration > 0}
        {boxes.length} box{boxes.length === 1 ? '' : 'es'} ·
        keeping {keptInRange.toFixed(1)}s of {(trimEnd - trimStart).toFixed(1)}s ·
        {isManual ? 'edited' : 'auto'}
      {:else}
        Process a clip to edit its trim
      {/if}
    </span>
    {#if duration > 0}
      <button
        type="button"
        class="mini cut"
        class:active={cutMode}
        disabled={disabled}
        on:click={() => (cutMode = !cutMode)}
        title="Drag across a keep box to remove that section"
      >
        {cutMode ? 'Cutting…' : 'Cut'}
      </button>
      <button type="button" class="mini" disabled={disabled || !isManual} on:click={resetAuto}>
        Auto
      </button>
      <button type="button" class="mini" disabled={disabled} on:click={keepEverything}>
        Keep all
      </button>
      <span class="th-wrap" title={disabled
        ? 'Wait for the current job to finish'
        : voiceProbs.length < 2
          ? 'Process a clip first — the threshold editor needs the voice analysis of a loaded clip'
          : ''}>
        <button
          type="button"
          class="mini"
          class:active={thresholdMode}
          disabled={disabled || voiceProbs.length < 2}
          on:click={toggleThreshold}
          title="Visual threshold editor: drag the line to preview what gets cut"
        >
          {thresholdMode ? 'Threshold…' : 'Threshold'}
        </button>
      </span>
      {#if thresholdMode && previewSegments}
        <button type="button" class="mini apply" disabled={disabled} on:click={applyThresholdPreview}>
          Apply {previewSegments.length} box{previewSegments.length === 1 ? '' : 'es'}
        </button>
        <button type="button" class="mini" disabled={disabled} on:click={cancelThresholdPreview}>
          Cancel
        </button>
      {/if}
    {/if}
  </div>

  {#if duration > 0}
    <div class="track" class:cutting={cutMode} bind:this={track} on:pointerdown={onTrackDown}>
      {#if waveform.length > 1 && duration > 0}
        <svg class="wave" viewBox="0 0 600 40" preserveAspectRatio="none">
          <polygon
            points={`0,40 ${waveform
              .map((v, i) => `${(i / (waveform.length - 1)) * 600},${40 - v * 38}`)
              .join(' ')} 600,40`}
          />
        </svg>
      {/if}
      {#if !thresholdMode && voiceProbs.length > 1 && duration > 0}
        <!-- faint voice-activity curve under the loudness: shows WHY boxes form -->
        <svg class="wave probhint" viewBox="0 0 600 40" preserveAspectRatio="none">
          <polygon
            points={`0,40 ${voiceProbs
              .map((v, i) => `${(i / (voiceProbs.length - 1)) * 600},${40 - v * 38}`)
              .join(' ')} 600,40`}
          />
        </svg>
      {/if}
      {#if thresholdMode && voiceProbs.length > 1 && duration > 0}
        <svg class="wave probwave" viewBox="0 0 600 40" preserveAspectRatio="none">
          <!-- dim everything the threshold would cut -->
          <polygon
            class="cutfill"
            points={`0,40 ${voiceProbs
              .map((v, i) => `${(i / (voiceProbs.length - 1)) * 600},${40 - v * 38}`)
              .join(' ')} 600,40`}
          />
          <!-- brighten kept regions above threshold -->
          <clipPath id="keptclip">
            {#each displayRanges as [a, b]}
              <rect x={a * 600} y="0" width={Math.max(1, (b - a) * 600)} height="40" />
            {/each}
          </clipPath>
          <polygon
            class="keepfill"
            clip-path="url(#keptclip)"
            points={`0,40 ${voiceProbs
              .map((v, i) => `${(i / (voiceProbs.length - 1)) * 600},${40 - v * 38}`)
              .join(' ')} 600,40`}
          />
          {#if Math.abs(appliedThreshold - threshold) > 0.005}
            <!-- dim line: the currently APPLIED value -->
            <line
              class="threshline applied"
              x1="0" y1={40 - clamp(appliedThreshold, 0.05, 0.95) * 38} x2="600" y2={40 - clamp(appliedThreshold, 0.05, 0.95) * 38}
            />
          {/if}
          <line
            class="threshline"
            x1="0" y1={40 - threshold * 38} x2="600" y2={40 - threshold * 38}
          />
        </svg>
        <div
          class="threshhandle"
          style={`bottom:${threshold * 100}%`}
          role="slider"
          aria-label="Voice threshold {Math.round(threshold * 100)}%"
          aria-valuemin="0" aria-valuemax="100" aria-valuenow={Math.round(threshold * 100)}
          tabindex="0"
          bind:this={threshHandle}
          on:pointerdown={onThreshDown}
          on:keydown={(e) => {
            if (e.key === 'ArrowUp') { threshold = clamp(threshold + 0.01, 0.05, 0.95); e.preventDefault(); }
            if (e.key === 'ArrowDown') { threshold = clamp(threshold - 0.01, 0.05, 0.95); e.preventDefault(); }
            if (e.key === '[') { threshold = clamp(threshold - 0.01, 0.05, 0.95); e.preventDefault(); }
            if (e.key === ']') { threshold = clamp(threshold + 0.01, 0.05, 0.95); e.preventDefault(); }
          }}
        >
          <span class="threshlabel">{Math.round(threshold * 100)}%</span>
        </div>
        <input
          class="threshnum"
          type="number" min="5" max="95" step="0.5"
          bind:this={numInput}
          value={Math.round(threshold * 1000) / 10}
          on:change={commitNum}
          on:keydown={(e) => { if (e.key === 'Enter') { commitNum(); e.preventDefault(); } e.stopPropagation(); }}
          title="Exact threshold %"
        />
      {/if}
      <div class="blocks">
        {#each gapBlocks as [a, b]}
          <button
            type="button"
            class="gap"
            style={`left:${(a / duration) * 100}%;width:${((b - a) / duration) * 100}%`}
            title={`Removed ${fmt(a)}–${fmt(b)} (${(b - a).toFixed(1)}s) — click to keep this section`}
            on:click={() => addGap(a, b)}
          >
            {#if (b - a) / duration > 0.03}
              <span class="gaplabel">cut</span>
            {/if}
          </button>
        {/each}

        {#each boxes as [s, e], i}
          <div
            class="cropbox"
            role="group"
            aria-label={`Kept ${fmt(s)} to ${fmt(e)}`}
            style={`left:${(s / duration) * 100}%;width:${((e - s) / duration) * 100}%`}
            title={cutMode
              ? 'Drag across this box to remove a section'
              : `Kept ${fmt(s)}–${fmt(e)} (${(e - s).toFixed(1)}s) · drag edges to resize · double-click to remove`}
            on:pointerdown={(ev) => onBoxDown(ev, i)}
            on:dblclick|stopPropagation={() => onBoxDblClick(i)}
          >
            {#if (e - s) / duration > 0.03}
              <span class="boxlabel">{fmt(s)}–{fmt(e)}</span>
            {/if}
            <button
              type="button"
              class="edge left"
              aria-label="Resize section start"
              on:pointerdown|stopPropagation={(ev) => onEdgeDown(ev, i, 'left')}
              on:click|stopPropagation={() => {}}
            ></button>
            <button
              type="button"
              class="edge right"
              aria-label="Resize section end"
              on:pointerdown|stopPropagation={(ev) => onEdgeDown(ev, i, 'right')}
              on:click|stopPropagation={() => {}}
            ></button>
          </div>
        {/each}

        {#if cutRange && cutRange.end - cutRange.start > 0.005}
          <div
            class="cutrange"
            style={`left:${(cutRange.start / duration) * 100}%;width:${((cutRange.end - cutRange.start) / duration) * 100}%`}
          ></div>
        {/if}

        <div class="dim" style={`left:0;width:${(trimStart / duration) * 100}%`}></div>
        <div class="dim" style={`left:${(trimEnd / duration) * 100}%;right:0`}></div>
      </div>

      <div class="trimline" style={`left:${(trimStart / duration) * 100}%`}></div>
      <div class="trimline" style={`left:${(trimEnd / duration) * 100}%`}></div>
      <div class="handle start" style={`left:${(trimStart / duration) * 100}%`}>
        <span class="grip"></span>
      </div>
      <div class="handle end" style={`left:${(trimEnd / duration) * 100}%`}>
        <span class="grip"></span>
      </div>
    </div>

    <div class="ruler">
      {#each ticks as t}
        <span class="tick" style={`left:${(t / duration) * 100}%`}>{fmt(t)}</span>
      {/each}
    </div>

    <div class="legend">
      <span><i class="sw kept"></i> keep box</span>
      <span><i class="sw cut"></i> removed — click to keep</span>
      <span><i class="sw trim"></i> trimmed out</span>
      <span class="hint">
        {#if cutMode}
          cut mode: drag across a keep box to remove that section · click Cut again to exit
        {:else}
          drag box edges to resize · double-click a box to remove · gold tabs at the top trim start/end
        {/if}
      </span>
    </div>
  {:else}
    <div class="empty">No clip loaded.</div>
  {/if}
</div>

<style>
  .timeline {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .head {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .title {
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--accent);
  }
  .meta {
    font-size: 11px;
    color: var(--muted);
    flex: 1;
    min-width: 160px;
  }
  .mini {
    font-size: 11px;
    padding: 3px 9px;
    border-radius: 6px;
    border: 1px solid var(--border);
    background: rgba(255, 255, 255, 0.04);
    color: var(--text);
    cursor: pointer;
  }
  .mini:disabled {
    opacity: 0.35;
    cursor: not-allowed;
  }
  .th-wrap {
    display: inline-flex;
    cursor: help;
  }
  .th-wrap > button {
    pointer-events: none;  /* let the wrapper own hover/tooltip while disabled */
  }
  .th-wrap > button:not(:disabled) {
    pointer-events: auto;  /* enabled button keeps its own click handling */
  }
  .mini.cut.active {
    background: rgba(239, 68, 68, 0.18);
    border-color: #ef4444;
    color: #fecaca;
  }
  .track {
    position: relative;
    height: 68px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: #202028;
    touch-action: none;
    user-select: none;
    cursor: default;
  }
  .wave {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    pointer-events: none;
    opacity: 0.55;
  }
  .probwave {
    opacity: 0.75;
  }
  .probhint {
    opacity: 0.22;
  }
  .probhint polygon {
    fill: #4ade80;
  }
  .probwave .cutfill {
    fill: rgba(148, 163, 184, 0.35);
  }
  .probwave .keepfill {
    fill: rgba(52, 211, 153, 0.75);
  }
  .probwave .threshline {
    stroke: #fbbf24;
    stroke-width: 1.5;
    stroke-dasharray: 4 3;
  }
  .probwave .threshline.applied {
    stroke: rgba(251, 191, 36, 0.35);
    stroke-dasharray: 2 4;
  }
  .threshnum {
    position: absolute;
    right: 0;
    bottom: -26px;
    width: 58px;
    padding: 2px 4px;
    font-size: 11px;
    color: #fbbf24;
    background: rgba(0, 0, 0, 0.55);
    border: 1px solid rgba(251, 191, 36, 0.5);
    border-radius: 4px;
    text-align: center;
  }
  .threshnum::-webkit-outer-spin-button,
  .threshnum::-webkit-inner-spin-button { opacity: 1; }
  .threshhandle {
    position: absolute;
    left: 0;
    right: 0;
    height: 14px;
    margin-bottom: -7px;
    cursor: ns-resize;
    z-index: 5;
  }
  .threshhandle::before {
    content: '';
    position: absolute;
    left: 0;
    right: 0;
    top: 6px;
    height: 2px;
    background: #fbbf24;
  }
  .threshlabel {
    position: absolute;
    right: 4px;
    top: -14px;
    font-size: 10px;
    font-weight: 600;
    color: #fbbf24;
    text-shadow: 0 1px 2px rgba(0, 0, 0, 0.7);
  }
  button.mini.apply {
    border-color: var(--accent, #38bdf8);
    color: var(--accent, #38bdf8);
    font-weight: 600;
  }
  button.mini.active {
    border-color: #fbbf24;
    color: #fbbf24;
  }
  .wave polygon {
    fill: rgba(125, 211, 252, 0.5);
  }
  .track.cutting {
    cursor: crosshair;
  }
  .track.cutting .cropbox {
    cursor: crosshair;
    box-shadow: inset 0 0 0 1px rgba(239, 68, 68, 0.55);
  }
  .track.cutting .edge,
  .track.cutting .gap {
    pointer-events: none;
  }
  .dragging .track {
    cursor: ew-resize;
  }
  .disabled .track {
    pointer-events: none;
    opacity: 0.6;
  }
  .blocks {
    position: absolute;
    inset: 0;
    overflow: hidden;
    border-radius: 7px;
  }
  .gap {
    position: absolute;
    top: 0;
    bottom: 0;
    padding: 0;
    border: 0;
    border-right: 1px solid rgba(0, 0, 0, 0.35);
    background: repeating-linear-gradient(
      135deg,
      #33333c,
      #33333c 6px,
      #2b2b33 6px,
      #2b2b33 12px
    );
    cursor: pointer;
    font: inherit;
  }
  .gap:hover {
    filter: brightness(1.25);
  }
  .gaplabel {
    position: absolute;
    left: 50%;
    top: 50%;
    transform: translate(-50%, -50%);
    font-size: 9px;
    font-weight: 700;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: rgba(255, 255, 255, 0.35);
    pointer-events: none;
  }
  .cropbox {
    position: absolute;
    top: 6px;
    bottom: 6px;
    border-radius: 5px;
    border: 1px solid rgba(0, 0, 0, 0.5);
    background: linear-gradient(180deg, #00e676, #00b85f);
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.45);
    display: flex;
    align-items: center;
    box-sizing: border-box;
  }
  .boxlabel {
    position: absolute;
    left: 10px;
    right: 10px;
    top: 50%;
    transform: translateY(-50%);
    font-size: 9px;
    font-weight: 700;
    color: rgba(0, 0, 0, 0.6);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    pointer-events: none;
  }
  .edge {
    position: absolute;
    top: -6px;
    bottom: -6px;
    width: 20px;
    padding: 0;
    border: 0;
    background: transparent;
    cursor: ew-resize;
    z-index: 3;
    touch-action: none;
  }
  .edge.left { left: -10px; }
  .edge.right { right: -10px; }
  .edge::after {
    content: '';
    position: absolute;
    left: 50%;
    top: 3px;
    bottom: 3px;
    width: 6px;
    margin-left: -3px;
    border-radius: 3px;
    background: #00a84f;
    box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.5);
  }
  .edge:hover::after {
    background: #b9ffd6;
  }
  .dim {
    position: absolute;
    top: 0;
    bottom: 0;
    pointer-events: none;
    background: repeating-linear-gradient(
      45deg,
      rgba(0, 0, 0, 0.55),
      rgba(0, 0, 0, 0.55) 5px,
      rgba(0, 0, 0, 0.72) 5px,
      rgba(0, 0, 0, 0.72) 10px
    );
    z-index: 2;
  }
  .cutrange {
    position: absolute;
    top: 0;
    bottom: 0;
    z-index: 5;
    pointer-events: none;
    background: repeating-linear-gradient(
      135deg,
      rgba(239, 68, 68, 0.5),
      rgba(239, 68, 68, 0.5) 6px,
      rgba(185, 28, 28, 0.5) 6px,
      rgba(185, 28, 28, 0.5) 12px
    );
    border-left: 2px solid #f87171;
    border-right: 2px solid #f87171;
  }
  .trimline {
    position: absolute;
    top: 0;
    bottom: 0;
    width: 2px;
    margin-left: -1px;
    background: #ffd600;
    box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.45);
    pointer-events: none;
    z-index: 4;
  }
  .handle {
    position: absolute;
    top: 0;
    height: 22px;
    width: 18px;
    margin-left: -9px;
    z-index: 6;
    cursor: ew-resize;
    display: flex;
    align-items: center;
    justify-content: center;
    touch-action: none;
  }
  .grip {
    position: relative;
    width: 10px;
    height: 20px;
    border-radius: 3px;
    background: #ffd600;
    box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.55);
  }
  .grip::after {
    content: '';
    position: absolute;
    left: 3px;
    top: 5px;
    bottom: 5px;
    width: 4px;
    background: rgba(0, 0, 0, 0.45);
  }
  .ruler {
    position: relative;
    height: 16px;
  }
  .tick {
    position: absolute;
    top: 0;
    transform: translateX(-50%);
    font-size: 9px;
    color: var(--muted);
    white-space: nowrap;
  }
  .tick:first-child { transform: none; }
  .tick:last-child { transform: translateX(-100%); }
  .legend {
    display: flex;
    align-items: center;
    gap: 12px;
    flex-wrap: wrap;
    font-size: 11px;
    color: var(--muted);
  }
  .legend span {
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }
  .sw {
    width: 10px;
    height: 10px;
    border-radius: 2px;
    display: inline-block;
  }
  .sw.kept { background: #00e676; }
  .sw.cut {
    background: repeating-linear-gradient(135deg, #33333c, #33333c 3px, #2b2b33 3px, #2b2b33 6px);
    border: 1px solid #444;
  }
  .sw.trim {
    background: repeating-linear-gradient(45deg, #1c1c1c, #1c1c1c 3px, #3a3a3a 3px, #3a3a3a 6px);
  }
  .hint {
    margin-left: auto;
    font-style: italic;
  }
  .empty {
    font-size: 12px;
    color: var(--muted);
    padding: 10px 0;
  }
</style>