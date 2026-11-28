const jsonHeaders = { 'Content-Type': 'application/json' };

async function req(path, options = {}) {
  const res = await fetch(path, options);
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body && body.detail) detail = body.detail;
    } catch {
      /* non-JSON error body */
    }
    // FastAPI 422s carry a LIST of dicts as detail — stringifying one into
    // an Error shows "[object Object]". Flatten any non-string detail.
    if (typeof detail !== 'string') {
      try {
        detail = detail.map
          ? detail.map((d) => (d && d.msg) || JSON.stringify(d)).join('; ')
          : JSON.stringify(detail);
      } catch {
        detail = String(detail);
      }
    }
    throw new Error(detail);
  }
  return res.json();
}

export const getState = () => req('/api/state');
export const getSettings = () => req('/api/settings');
export const saveSettings = (settings) =>
  req('/api/settings', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ settings })
  });
export const resetSettings = () => req('/api/reset', { method: 'POST' });
export const sendChat = (message) =>
  req('/api/chat', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ message })
  });
export const startProcess = (url) =>
  req('/api/process', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ url })
  });
export const startRerender = () => req('/api/rerender', { method: 'POST' });
export const getFonts = () => req('/api/fonts');
export const getWaveform = () => req('/api/waveform');
export const getLibrary = () => req('/api/library');
export const loadLibrary = (index) =>
  req('/api/library/load', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ index })
  });
export const calibrateSilence = () => req('/api/calibrate_silence', { method: 'POST' });
export const saveDefaults = (settings) =>
  req('/api/save_defaults', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ settings })
  });
export const postPostFx = (spec) =>
  req('/api/postfx', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify(spec)
  });

export const getUploadStatus = () => req('/api/uploads/status');
export const startUploads = (payload) =>
  req('/api/uploads', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify(payload)
  });
export const youtubeAuth = () =>
  req('/api/uploads/youtube_auth', { method: 'POST' });
export const saveTiktokSession = (sessionid) =>
  req('/api/uploads/tiktok_session', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ sessionid })
  });

export const getVod = () => req('/api/vod');
export const startVodScan = (url, refresh = false) =>
  req('/api/vod/scan', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ url, refresh })
  });
export const selectVodMoment = (start, end, pad = 45) =>
  req('/api/vod/select', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ start, end, pad })
  });

/**
 * Subscribe to a render job's Server-Sent Events stream.
 * Returns the EventSource so the caller can close it.
 */
export function subscribeJob(jobId, handlers) {
  const es = new EventSource(`/api/jobs/${jobId}/events`);
  es.onmessage = (ev) => {
    let msg;
    try {
      msg = JSON.parse(ev.data);
    } catch {
      return;
    }
    handlers[msg.type]?.(msg);
    if (msg.type === 'done' || msg.type === 'error') es.close();
  };
  es.onerror = () => {
    es.close();
    handlers.close?.();
  };
  return es;
}
