"""Compare VAD engines on a real clip: segment counts, totals, timing.

Usage:
    uv run python scripts/vad_compare.py <clip.mp4> [--seconds 600]

Runs silero and ina on the same audio, prints per-engine segment count,
kept total, and the largest disagreement windows so you can eyeball which
engine matches the actual speech.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import clipapp as core  # noqa: E402


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    src = sys.argv[1]
    seconds = 600
    if "--seconds" in sys.argv:
        seconds = int(sys.argv[sys.argv.index("--seconds") + 1])

    wav = core.ensure_caption_audio(src)
    audio = core.load_wav_16k_mono(wav)
    if len(audio) > 16000 * seconds:
        audio = audio[: 16000 * seconds]
    dur = len(audio) / 16000
    print(f"analyzing first {dur:.1f}s of {src}")

    results = {}
    # silero
    t0 = time.time()
    model = core.get_vad_model()
    _, probs = model.speech_timestamps(audio, return_probs=True)
    sil = core.threshold_probs_to_segments(
        probs, float(core.load_settings().get("vad_threshold") or 0.5),
        {**core.DEFAULT_SETTINGS})
    results["silero"] = (sil, time.time() - t0)

    # ina (writes a temp wav — ina wants a file path)
    t0 = time.time()
    tmp = Path("downloads/_ina_tmp.wav")
    tmp.write_bytes(Path(wav).read_bytes())
    ina = core._ina_segments(str(tmp), {**core.DEFAULT_SETTINGS})
    results["ina"] = (ina, time.time() - t0)
    tmp.unlink(missing_ok=True)

    print(f"\n{'engine':8} {'segs':>6} {'kept':>9} {'time':>7}")
    for name, (segs, dt) in results.items():
        total = sum(e - s for s, e in segs)
        print(f"{name:8} {len(segs):>6} {total:>8.1f}s {dt:>6.1f}s")

    # disagreement windows: kept by one, cut by the other
    def covered(segs):
        mark = [False] * int(dur * 10 + 1)
        for s, e in segs:
            for i in range(int(s * 10), min(int(e * 10), len(mark) - 1) + 1):
                mark[i] = True
        return mark

    a, b = covered(results["silero"][0]), covered(results["ina"][0])
    sil_only, ina_only, start = [], [], None
    for i, m in enumerate(zip(a, b)):
        if m[0] and not m[1]:
            if start is None:
                start = i / 10
        elif start is not None:
            sil_only.append((start, i / 10))
            start = None
    for i, m in enumerate(zip(a, b)):
        if m[1] and not m[0]:
            if start is None:
                start = i / 10
        elif start is not None:
            ina_only.append((start, i / 10))
            start = None
    print(f"\nsilero-only regions: {len(sil_only)} ({sum(e-s for s,e in sil_only):.1f}s)")
    for s, e in sorted(sil_only, key=lambda x: x[1] - x[0], reverse=True)[:8]:
        print(f"  {s:8.1f} - {e:8.1f}  ({e - s:5.1f}s)")
    print(f"ina-only regions:    {len(ina_only)} ({sum(e-s for s,e in ina_only):.1f}s)")
    for s, e in sorted(ina_only, key=lambda x: x[1] - x[0], reverse=True)[:8]:
        print(f"  {s:8.1f} - {e:8.1f}  ({e - s:5.1f}s)")

    out = Path("downloads/_vad_compare.json")
    out.write_text(json.dumps({
        k: {"segments": v[0], "seconds": round(v[1], 2)} for k, v in results.items()
    }, indent=2))
    print(f"\nsaved {out}")


if __name__ == "__main__":
    main()
