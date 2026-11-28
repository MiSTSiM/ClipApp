"""Find short-form clip moments in a long VOD transcript.

Pipeline:
    yt-dlp info -> yt-dlp subtitles (json3) -> transcript lines
    -> time windows -> local LLM (Ollama) picks line-id ranges -> merge/rank

The model never invents timestamps: it returns transcript line ids and Python
maps those back to seconds, so a hallucinated number can only pick a different
line, never an out-of-range timestamp. Transcripts and results are cached under
cache/vod/<video_id>/ so re-opening the tab is instant.
"""

from __future__ import annotations

import bisect
import json
import os
import re
import shutil
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import clipapp as core

CACHE = core.ROOT / "cache" / "vod"
CACHE.mkdir(parents=True, exist_ok=True)

MAX_WORKERS = 3           # concurrent LLM window calls during scan()
URL_INDEX = CACHE / "_url_index.json"

_ollama_base = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/")
if _ollama_base.endswith("/v1"):
    _ollama_base = _ollama_base[:-3]
OLLAMA_CHAT_URL = _ollama_base + "/api/chat"
FINDER_MODEL = os.environ.get(
    "CLIP_FINDER_MODEL", os.environ.get("CLIP_TEXT_MODEL", "qwen2.5:3b-instruct")
)

WINDOW_S = 480.0          # transcript time per LLM call
WINDOW_OVERLAP_S = 60.0   # overlap so a moment on a boundary is still seen
MAX_LINES_PER_WINDOW = 260
MAX_MOMENTS = 30
EXCERPT_CHARS = 2400            # long enough to read the full setup + payoff
CONTEXT_LINES = 4               # transcript lines shown before/after the moment
CONTEXT_CHARS = 450
PREVIEW_PAD_S = 180.0           # widest context the UI can request on each side
PREVIEW_MAX_LINES = 320         # guard against very dense caption tracks
MIN_MOMENT_S = 8.0
MAX_MOMENT_S = 75.0
ANALYSIS_VERSION = 1      # bump to invalidate cached picks after prompt changes

Progress = Callable[[float, str], None] | None


# ---------------------------------------------------------------------------
# yt-dlp: info + subtitles
# ---------------------------------------------------------------------------
def probe_video(url: str) -> dict[str, Any]:
    """Fetch id/title/duration/uploader without downloading the video."""
    cmd = [
        "yt-dlp", "--no-warnings", "--no-playlist",
        "--print", "%(id)s\t%(title)s\t%(duration)s\t%(uploader)s",
        *_cookie_args(),
        url,
    ]
    res = core._run(cmd, timeout=180)
    line = (res.stdout or "").strip().splitlines()[-1:] or [""]
    parts = line[0].split("\t")
    if res.returncode != 0 or len(parts) < 2:
        raise RuntimeError(f"Could not read video info: {core._tail(res.stderr, 600)}")
    vid = parts[0].strip()
    try:
        duration = float(parts[2]) if len(parts) > 2 and parts[2] not in ("", "NA") else 0.0
    except ValueError:
        duration = 0.0
    return {
        "id": vid,
        "title": (parts[1] if len(parts) > 1 else "").strip() or vid,
        "duration": duration,
        "uploader": (parts[3] if len(parts) > 3 else "").strip(),
        "url": url,
    }


def _safe_id(video_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", video_id)[:80] or "video"


def add_speech_density(
    moments: list[dict[str, Any]], lines: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Attach a speech_density (caption lines per second) badge to moments.

    Denser moments read as more talkative; useful at a glance when picking.
    """
    out: list[dict[str, Any]] = []
    for moment in moments:
        updated = dict(moment)
        try:
            dur = float(updated.get("duration") or 0.0)
        except (TypeError, ValueError):
            dur = 0.0
        try:
            a = int(updated.get("start_line"))
            b = int(updated.get("end_line"))
        except (TypeError, ValueError):
            a, b = -1, -1
        n = (b - a + 1) if (0 <= a <= b < len(lines)) else 0
        updated["speech_density"] = round(n / dur, 2) if dur > 0.05 else 0.0
        out.append(updated)
    return out


def grab_frame(video_id: str, t: float, dest: Path) -> None:
    """Grab one frame from the cached VOD chunk nearest time t into dest."""
    cache = _cache_dir(video_id)
    chunks = sorted(cache.glob("chunk_*.mp4"))
    if not chunks:
        raise FileNotFoundError(f"No cached VOD chunk for {video_id}")
    # Single-chunk case is the norm: pick the chunk whose span contains t.
    chosen = chunks[0]
    offset = max(0.0, t)
    meta = cache / "chunk_meta.json"
    if meta.exists():
        try:
            spans = json.loads(meta.read_text(encoding="utf-8"))
            for span in spans:
                if span.get("start", 0) <= t <= span.get("end", 0):
                    chosen = cache / f"chunk_{int(span.get('index', 0))}.mp4"
                    offset = t - float(span.get("start", 0))
                    break
        except Exception:
            pass
    dest.parent.mkdir(parents=True, exist_ok=True)
    core._run([
        "ffmpeg", "-y", "-loglevel", "error", "-ss", f"{offset:.2f}",
        "-i", str(chosen), "-frames:v", "1", str(dest),
    ])


def fetch_video_thumb(video_id: str, dest: Path) -> None:
    """Download the video-level thumbnail from i.ytimg.com into dest."""
    import urllib.request

    dest.parent.mkdir(parents=True, exist_ok=True)
    for url in (
        f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        f"https://i.ytimg.com/vi/{video_id}/default.jpg",
    ):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = r.read()
            if data and len(data) > 512:
                dest.write_bytes(data)
                return
        except Exception:
            continue
    raise FileNotFoundError(f"No thumbnail for {video_id}")


def _cache_dir(video_id: str) -> Path:
    d = CACHE / _safe_id(video_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _sub_langs() -> list[str]:
    # Only the original English track and its auto-caption twin: requesting
    # every regional alias causes extra YouTube requests and 429s.
    return ["en", "en-orig"]


def _cookie_args() -> list[str]:
    """Optional cookies, for VODs behind a YouTube bot/age check."""
    browser = os.environ.get("CLIP_COOKIES_FROM_BROWSER", "").strip()
    return ["--cookies-from-browser", browser] if browser else []


def download_subtitles(url: str, video_id: str, workdir: Path) -> Path:
    """Download the best English json3 caption track and return its path."""
    workdir.mkdir(parents=True, exist_ok=True)
    # Remove stale caption files so we never parse a previous video's track.
    for old in workdir.glob("*.json3"):
        try:
            old.unlink()
        except OSError:
            pass
    out_tpl = str(workdir / "%(id)s.%(ext)s")
    cmd = [
        "yt-dlp", "--no-warnings", "--no-playlist", "--skip-download",
        "--write-subs", "--write-auto-subs",
        "--sub-langs", ",".join(_sub_langs()),
        "--sub-format", "json3",
        "-o", out_tpl,
        *_cookie_args(),
        url,
    ]
    res = core._run(cmd, timeout=300)
    files = sorted(workdir.glob("*.json3"))
    if not files:
        raise RuntimeError(
            "No English captions found for this VOD. Enable auto-captions on "
            "YouTube, or pick a VOD that has subtitles. "
            + core._tail(res.stderr, 500)
        )
    # Prefer human/most-complete tracks: largest file is the most detailed.
    return max(files, key=lambda p: p.stat().st_size)


# ---------------------------------------------------------------------------
# Caption parsing
# ---------------------------------------------------------------------------
def parse_json3(path: Path) -> list[dict[str, Any]]:
    """json3 -> [{start,end,text}], with rolling-caption duplicates removed."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - corrupt caption track
        raise RuntimeError(f"Could not parse captions: {exc}") from exc

    raw: list[dict[str, Any]] = []
    for ev in data.get("events") or []:
        text = "".join((seg or {}).get("utf8", "") for seg in (ev.get("segs") or []))
        text = re.sub(r"\s+", " ", text).strip()
        if not text:
            continue
        try:
            start = float(ev.get("tStartMs", 0)) / 1000.0
            dur = float(ev.get("dDurationMs", 0)) / 1000.0
        except (TypeError, ValueError):
            continue
        raw.append({"start": start, "end": start + dur if dur > 0 else start + 2.5, "text": text})

    # YouTube auto-captions arrive as a rolling window: the same sentence is
    # emitted repeatedly, growing/shrinking. Collapse repeats and keep the
    # longest version.
    lines: list[dict[str, Any]] = []
    for ln in raw:
        if lines:
            prev = lines[-1]
            same_slot = abs(ln["start"] - prev["start"]) < 0.15
            if ln["text"] == prev["text"]:
                prev["end"] = max(prev["end"], ln["end"])
                continue
            if same_slot:
                if len(ln["text"]) > len(prev["text"]):
                    prev["text"] = ln["text"]
                    prev["end"] = max(prev["end"], ln["end"])
                continue
            if ln["start"] <= prev["end"] + 0.4 and ln["text"].startswith(prev["text"] + " "):
                prev["text"] = ln["text"]
                prev["end"] = max(prev["end"], ln["end"])
                continue
        lines.append(dict(ln))

    # Keep line ends from swallowing the next line.
    for i, ln in enumerate(lines[:-1]):
        nxt = lines[i + 1]["start"]
        if nxt > ln["start"] and ln["end"] > nxt:
            ln["end"] = nxt
        if ln["end"] - ln["start"] < 0.2:
            ln["end"] = ln["start"] + 0.2
    return lines


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------
def load_transcript(video_id: str) -> dict[str, Any] | None:
    p = _cache_dir(video_id) / "transcript.json"
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("lines"):
            return data
    except Exception:
        pass
    return None


def save_transcript(video_id: str, data: dict[str, Any]) -> None:
    p = _cache_dir(video_id) / "transcript.json"
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _result_path(video_id: str) -> Path:
    return _cache_dir(video_id) / "moments.json"


def load_result(video_id: str) -> dict[str, Any] | None:
    p = _result_path(video_id)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("version") == ANALYSIS_VERSION:
            return data
    except Exception:
        pass
    return None


def save_result(video_id: str, data: dict[str, Any]) -> None:
    _result_path(video_id).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------------------
# LLM
# ---------------------------------------------------------------------------
def _ollama_json(messages: list[dict[str, str]], timeout: float = 600.0) -> dict | None:
    payload = {
        "model": FINDER_MODEL,
        "messages": messages,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.25, "num_ctx": 8192, "num_predict": 700},
    }
    req = urllib.request.Request(
        OLLAMA_CHAT_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - surface a readable message
        raise RuntimeError(f"Local model request failed: {exc}") from exc
    content = (body.get("message") or {}).get("content") or ""
    return core._json_extract(content)


def _mmss(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 60)}:{int(t % 60):02d}"


def _window_prompt(lines: list[dict[str, Any]], ids: list[int], max_picks: int) -> str:
    rows = "\n".join(f"[{i}] {_mmss(lines[i]['start'])} {lines[i]['text']}" for i in ids)
    return (
        "You are an expert short-form clip picker for a streamer's VOD.\n"
        "Below are transcript lines in order. Each line has an integer id and its start time.\n\n"
        "Pick up to {n} moments that would make a funny, surprising, or compelling short "
        "(TikTok / Shorts / Reels, roughly 15-60 seconds). Favor:\n"
        "- jokes, punchlines, and comedic timing\n"
        "- unexpected reactions, fails, rage, hype, or genuine surprise\n"
        "- strong opinions, arguments, or hot takes\n"
        "- self-contained stories or rants with a clear payoff\n"
        "Avoid: intros/outros, sponsor reads, ads, housekeeping, dead air, and moments "
        "that only make sense with earlier context.\n\n"
        "Rules:\n"
        "- Start and end on line boundaries, using the bracketed ids.\n"
        "- Keep the moment between 10 and 60 seconds of transcript time (never over 75).\n"
        "- Start at the beginning of the thought and end after the payoff.\n"
        "- Only return genuinely clip-worthy moments. Returning zero is allowed.\n"
        "- score is 0-100: how likely this is a good short.\n\n"
        "Return strictly this JSON shape, no prose:\n"
        '{{"moments":[{{"start_id":12,"end_id":18,"title":"short catchy title",'
        '"reason":"what makes it funny or interesting","score":82}}]}}\n\n'
        "Transcript:\n{rows}"
    ).format(n=max_picks, rows=rows)


def _windows(lines: list[dict[str, Any]]) -> list[list[int]]:
    if not lines:
        return []
    end_t = lines[-1]["end"]
    step = max(30.0, WINDOW_S - WINDOW_OVERLAP_S)
    # Line starts are sorted (json3 events are chronological), so bisect each
    # window's [t0, t1) span instead of rescanning every line (F4).
    starts = [ln["start"] for ln in lines]
    out: list[list[int]] = []
    t0 = 0.0
    while t0 < end_t and len(out) < 200:
        t1 = t0 + WINDOW_S
        lo = bisect.bisect_left(starts, t0)
        # a line started before t0 but still running overlaps: walk back
        while lo > 0 and lines[lo - 1]["end"] > t0:
            lo -= 1
        hi = bisect.bisect_left(starts, t1)
        ids = list(range(lo, min(hi, len(lines))))
        if ids:
            out.extend(_split_ids(ids))
        t0 += step
    return out


def _split_ids(ids: list[int]) -> list[list[int]]:
    if len(ids) <= MAX_LINES_PER_WINDOW:
        return [ids]
    mid = len(ids) // 2
    return _split_ids(ids[:mid]) + _split_ids(ids[mid:])


def _clamp_int(v: Any, lo: int, hi: int) -> int | None:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return max(lo, min(hi, n))


def _excerpt_for(lines: list[dict[str, Any]], start_line: Any, end_line: Any) -> str:
    """Rebuild a readable transcript excerpt from cached line ids."""
    try:
        a, b = int(start_line), int(end_line)
    except (TypeError, ValueError):
        return ""
    if a < 0 or b < a or a >= len(lines):
        return ""
    b = min(b, len(lines) - 1)
    return " ".join(ln["text"] for ln in lines[a : b + 1])[:EXCERPT_CHARS]


def _context_for(
    lines: list[dict[str, Any]], a: int, b: int
) -> tuple[str, str]:
    """A few transcript lines before/after the moment, for preview context."""
    before = " ".join(ln["text"] for ln in lines[max(0, a - CONTEXT_LINES) : a])
    after = " ".join(ln["text"] for ln in lines[b + 1 : b + 1 + CONTEXT_LINES])
    return before[-CONTEXT_CHARS:], after[:CONTEXT_CHARS]


def _preview_for(
    lines: list[dict[str, Any]], moment: dict[str, Any]
) -> list[dict[str, Any]]:
    """Every transcript line in the moment plus the widest selectable context.

    The UI trims this list down to the context amount the user picked, so one
    scan response covers every pad setting without another model call.
    """
    try:
        start = float(moment.get("start"))
        end = float(moment.get("end"))
        a = int(moment.get("start_line"))
        b = int(moment.get("end_line"))
    except (TypeError, ValueError):
        return []
    lo = max(0.0, start - PREVIEW_PAD_S)
    hi = end + PREVIEW_PAD_S
    out: list[dict[str, Any]] = []
    for i, ln in enumerate(lines):
        ln_start = float(ln["start"])
        ln_end = float(ln.get("end", ln_start))
        if ln_end <= lo or ln_start >= hi:
            continue
        in_moment = (a <= i <= b) or (ln_end > start + 0.05 and ln_start < end - 0.05)
        out.append({
            "t": round(ln_start, 1),
            "text": ln["text"],
            "moment": bool(in_moment),
        })
        if len(out) >= PREVIEW_MAX_LINES:
            break
    return out


def _with_excerpts(
    moments: list[dict[str, Any]], lines: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Refresh preview text, so older caches also get longer excerpts/context."""
    out: list[dict[str, Any]] = []
    for moment in moments:
        if not isinstance(moment, dict):
            continue
        updated = dict(moment)
        excerpt = _excerpt_for(lines, moment.get("start_line"), moment.get("end_line"))
        if excerpt:
            updated["excerpt"] = excerpt
            try:
                a = int(moment.get("start_line"))
                b = min(int(moment.get("end_line")), len(lines) - 1)
            except (TypeError, ValueError):
                a, b = -1, -1
            if a >= 0 and b >= a:
                before, after = _context_for(lines, a, b)
                updated["context_before"] = before
                updated["context_after"] = after
        updated["preview"] = _preview_for(lines, moment)
        out.append(updated)
    return out


def _moments_from_response(
    data: dict | None, lines: list[dict[str, Any]], allowed: set[int] | None = None
) -> list[dict[str, Any]]:
    if not data:
        return []
    raw = data.get("moments")
    if not isinstance(raw, list):
        return []
    n = len(lines)
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        a = _clamp_int(item.get("start_id"), 0, n - 1)
        b = _clamp_int(item.get("end_id"), 0, n - 1)
        if a is None or b is None:
            continue
        if allowed is not None:
            lo, hi = min(allowed), max(allowed)
            if not (lo <= a <= hi and lo <= b <= hi):
                # The model referenced a line outside this window; ignore it
                # rather than mapping a hallucinated id onto unrelated speech.
                continue
        if a > b:
            a, b = b, a
        start = max(0.0, lines[a]["start"] - 0.4)
        end = min(lines[b]["end"] + 1.0, start + MAX_MOMENT_S, lines[-1]["end"])
        if end - start < MIN_MOMENT_S:
            continue
        try:
            score = max(0, min(100, int(float(item.get("score", 50)))))
        except (TypeError, ValueError):
            score = 50
        excerpt = " ".join(ln["text"] for ln in lines[a : b + 1])
        before, after = _context_for(lines, a, b)
        out.append({
            "start": round(start, 2),
            "end": round(end, 2),
            "duration": round(end - start, 2),
            "title": str(item.get("title") or "Untitled moment").strip()[:120],
            "reason": str(item.get("reason") or "").strip()[:300],
            "score": score,
            "start_line": a,
            "end_line": b,
            "excerpt": excerpt[:EXCERPT_CHARS],
            "context_before": before,
            "context_after": after,
        })
    return out


def _overlap_ratio(a: dict, b: dict) -> float:
    inter = max(0.0, min(a["end"], b["end"]) - max(a["start"], b["start"]))
    if inter <= 0:
        return 0.0
    union = max(a["end"], b["end"]) - min(a["start"], b["start"])
    return inter / union if union > 0 else 0.0


def _dedupe(moments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    picked: list[dict[str, Any]] = []
    for m in sorted(moments, key=lambda x: x["score"], reverse=True):
        if any(_overlap_ratio(m, p) > 0.55 for p in picked):
            continue
        picked.append(m)
    picked.sort(key=lambda x: x["start"])
    return picked[:MAX_MOMENTS]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def _url_index_load() -> dict[str, str]:
    try:
        data = json.loads(URL_INDEX.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _url_index_save(idx: dict[str, str]) -> None:
    try:
        URL_INDEX.write_text(json.dumps(idx), encoding="utf-8")
    except Exception:
        pass


def _normalize_url(url: str) -> str:
    """Collapse YouTube URL variants to one canonical form for the index."""
    m = (re.search(r"(?:v=|youtu\.be/|shorts/|live/)([\w-]{6,})", url or ""))
    return f"https://youtu.be/{m.group(1)}" if m else (url or "")


def _cached_scan_for_url(url: str) -> tuple[str, dict] | None:
    """Resolve a URL to its cached result without a yt-dlp probe (F3)."""
    idx = _url_index_load()
    vid = idx.get(url) or idx.get(_normalize_url(url))
    if not vid:
        # fall back to matching stored entries by video id in the URL itself
        m = re.search(r"(?:v=|youtu\.be/|shorts/|live/)([\w-]{6,})", url or "")
        if m and load_result(m.group(1)):
            vid = m.group(1)
        else:
            return None
    result = load_result(vid)
    if not result:
        return None
    return vid, result


def scan(url: str, refresh: bool = False, progress: Progress = None) -> dict[str, Any]:
    """Return cached moments or build them from captions + the local model."""
    def emit(frac: float, msg: str) -> None:
        if progress:
            progress(frac, msg)

    # Cached path first: skip the 1-3s yt-dlp probe entirely (F3).
    if not refresh:
        hit = _cached_scan_for_url(url)
        if hit:
            vid, cached = hit
            emit(1.0, "Loaded cached moments.")
            transcript = load_transcript(vid)
            info = cached.get("video") or {"id": vid, "url": url}
            moments = _with_excerpts(cached.get("moments") or [],
                                     (transcript or {}).get("lines") or [])
            moments = add_speech_density(moments, (transcript or {}).get("lines") or [])
            return {
                "status": f"Loaded {len(moments)} cached moment(s).",
                "video": info,
                "transcript": {
                    "lines": len((transcript or {}).get("lines") or []),
                    "span": round((transcript or {}).get("lines", [{}])[-1].get("end", 0.0), 1) if transcript else 0.0,
                    "cached": True,
                },
                "moments": moments,
                "model": cached.get("model", FINDER_MODEL),
                "windows": cached.get("windows", 0),
                "failures": cached.get("failures", 0),
                "cached": True,
            }

    emit(0.03, "Reading video info…")
    info = probe_video(url)
    vid = info["id"]
    workdir = _cache_dir(vid)
    # remember the mapping so the next scan skips the probe
    idx = _url_index_load()
    if idx.get(url) != vid:
        idx[url] = vid
        _url_index_save(idx)

    cached = None if refresh else load_result(vid)
    transcript = load_transcript(vid)
    if cached and transcript:
        emit(1.0, "Loaded cached moments.")
        moments = _with_excerpts(cached.get("moments") or [], transcript["lines"])
        stored = [{k: v for k, v in m.items() if k != "preview"} for m in moments]
        if stored != (cached.get("moments") or []):
            # Older caches stored shorter previews; keep the refreshed text.
            # The per-line preview is rebuilt on load instead of bloating the cache.
            cached["moments"] = stored
            try:
                save_result(vid, cached)
            except Exception:
                pass
        return {
            "status": f"Loaded {len(moments)} cached moment(s) for “{info['title']}”.",
            "video": cached.get("video") or info,
            "transcript": {
                "lines": len(transcript["lines"]),
                "span": round(transcript["lines"][-1]["end"], 1),
                "cached": True,
            },
            "moments": moments,
            "model": cached.get("model", FINDER_MODEL),
            "windows": cached.get("windows", 0),
            "failures": cached.get("failures", 0),
            "cached": True,
        }

    if transcript:
        emit(0.12, "Reusing cached transcript…")
    else:
        emit(0.08, "Downloading captions…")
        sub_path = download_subtitles(url, vid, workdir)
        emit(0.16, "Parsing transcript…")
        lines = parse_json3(sub_path)
        if not lines:
            raise RuntimeError("The caption track was empty.")
        transcript = {
            "video": info,
            "fetched_at": time.time(),
            "lines": lines,
        }
        save_transcript(vid, transcript)
        emit(0.22, f"Captured {len(lines)} caption lines.")

    lines = transcript["lines"]
    windows = _windows(lines)
    if not windows:
        raise RuntimeError("No speech was found in the captions.")

    emit(0.25, f"Analyzing {len(windows)} transcript window(s) with {FINDER_MODEL}…")
    moments: list[dict[str, Any]] = []
    failures = 0
    done_count = 0

    def analyze(window_ids: list[int]) -> list[dict[str, Any]] | None:
        prompt = _window_prompt(lines, window_ids, 2)
        data = None
        for attempt in range(2):
            try:
                data = _ollama_json([
                    {"role": "system", "content": "You only output valid JSON."},
                    {"role": "user", "content": prompt},
                ])
            except Exception:
                data = None
            if data is not None:
                break
        return data

    with ThreadPoolExecutor(max_workers=max(1, MAX_WORKERS)) as pool:
        for idx, data in zip(windows, pool.map(analyze, windows)):
            done_count += 1
            frac = 0.25 + 0.7 * (done_count / max(1, len(windows)))
            if data is None:
                failures += 1
                emit(frac, f"Window {done_count}/{len(windows)} returned no JSON; skipped.")
                continue
            moments.extend(_moments_from_response(data, lines, set(idx)))
            if done_count % max(1, len(windows) // 8) == 0:
                emit(frac, f"Scanned window {done_count}/{len(windows)}…")

    picked = _dedupe(moments)
    emit(0.98, "Ranking moments…")
    result = {
        "version": ANALYSIS_VERSION,
        "video": info,
        "model": FINDER_MODEL,
        "analyzed_at": time.time(),
        "windows": len(windows),
        "failures": failures,
        "moments": picked,
    }
    save_result(vid, result)
    emit(1.0, "Done.")
    span = lines[-1]["end"]
    return {
        "status": (
            f"Found {len(picked)} moment(s) in {len(windows)} window(s) "
            f"({_mmss(span)} of transcript)."
            + (f" {failures} window(s) failed." if failures else "")
        ),
        "video": info,
        "transcript": {
            "lines": len(lines),
            "span": round(span, 1),
            "cached": False,
        },
        "moments": picked,
        "model": FINDER_MODEL,
        "windows": len(windows),
        "failures": failures,
        "cached": False,
    }


def _hms(t: float) -> str:
    t = max(0.0, float(t))
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def section_bounds(start: float, end: float, duration: float = 0.0,
                   pad: float = 45.0) -> tuple[float, float]:
    """Grow a moment by `pad` seconds on each side, clamped to the VOD."""
    start = max(0.0, float(start))
    end = max(start, float(end))
    pad = max(0.0, float(pad))
    chunk_start = max(0.0, start - pad)
    chunk_end = end + pad
    if duration and duration > 0:
        chunk_end = min(float(duration), chunk_end)
    if chunk_end - chunk_start < 1.0:
        chunk_end = chunk_start + 1.0
    return round(chunk_start, 3), round(chunk_end, 3)


def download_section(url: str, start: float, end: float) -> str:
    """Download just one VOD section and replace downloads/input_clip.mp4."""
    if end - start < 1.0:
        raise ValueError("The selected moment is too short.")
    dest = core.DOWNLOADS / "input_clip.mp4"
    tmp = core.DOWNLOADS / "input_clip.part.mp4"
    if tmp.exists():
        try:
            tmp.unlink()
        except OSError:
            pass
    section = f"*{_hms(start)}-{_hms(end)}"
    cmd = [
        "yt-dlp", "--no-warnings", "--no-playlist",
        "--force-keyframes-at-cuts",
        "--download-sections", section,
        "-f", "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b",
        "--merge-output-format", "mp4",
        "-o", str(tmp),
        *_cookie_args(),
        url,
    ]
    res = core._run(cmd, timeout=1800)
    if res.returncode != 0 or not tmp.exists():
        raise RuntimeError(f"yt-dlp failed: {core._tail(res.stderr, 800)}")
    if dest.exists():
        dest.unlink()
    tmp.rename(dest)

    # Keep a copy of the section inside the VOD cache so grab_frame() can
    # serve timestamp-exact hover thumbnails without re-downloading.
    try:
        m = re.search(r"v=([\w-]{6,})", url) or re.search(
            r"(?:youtu\.be/|shorts/)([\w-]{6,})", url)
        if m:
            vid = _safe_id(m.group(1))
            cache = _cache_dir(vid)
            meta_path = cache / "chunk_meta.json"
            spans = []
            if meta_path.exists():
                try:
                    spans = json.loads(meta_path.read_text(encoding="utf-8"))
                except Exception:
                    spans = []
            idx = (max((int(s.get("index", 0)) for s in spans), default=-1)) + 1
            chunk = cache / f"chunk_{idx}.mp4"
            shutil.copyfile(dest, chunk)
            spans.append({
                "index": idx,
                "start": round(start, 3),
                "end": round(end, 3),
                "file": chunk.name,
            })
            # keep at most 24 chunks (a long session downloads many sections)
            if len(spans) > 24:
                old = spans.pop(0)
                try:
                    (cache / old.get("file", f"chunk_{old.get('index', 0)}.mp4")).unlink()
                except OSError:
                    pass
            meta_path.write_text(json.dumps(spans), encoding="utf-8")
    except Exception:
        pass  # thumbnails are best-effort; never fail the download

    return str(dest)


def load_last_result() -> dict[str, Any] | None:
    """Restore the most recent scan for GET /api/vod after a restart."""
    best: tuple[float, dict[str, Any]] | None = None
    for p in CACHE.glob("*/moments.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if data.get("version") != ANALYSIS_VERSION:
                continue
            ts = float(data.get("analyzed_at") or 0)
            if best is None or ts > best[0]:
                best = (ts, data)
        except Exception:
            continue
    if not best:
        return None
    data = best[1]
    vid = (data.get("video") or {}).get("id", "")
    transcript = load_transcript(vid) if vid else None
    moments = data.get("moments") or []
    if transcript:
        moments = _with_excerpts(moments, transcript["lines"])
        moments = add_speech_density(moments, transcript["lines"])
    return {
        "video": data.get("video"),
        "moments": moments,
        "model": data.get("model", FINDER_MODEL),
        "transcript": {
            "lines": len(transcript["lines"]) if transcript else 0,
            "span": round(transcript["lines"][-1]["end"], 1) if transcript else 0,
            "cached": True,
        },
        "cached": True,
    }
