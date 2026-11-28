# SDD ledger — plan: docs/plans/2026-11-25-postfx-gameplayonly.md
Task 1: complete (tests: uv run python -m pytest tests/test_parallel_export.py -v -> 3 passed)
Task 2: complete (tests: uv run python -m pytest tests/test_loudnorm.py tests/test_parallel_export.py -v -> 7 passed)
Task 3: complete (tests: uv run python -m pytest tests/test_gameplay_only.py -v -> 5 passed; also wired gameplay_only+loudnorm through export_videos and DEFAULT_SETTINGS)
Task 4: complete (tests: uv run python -m pytest tests/test_layout_vote.py -v -> 3 passed)
Task 5: complete (tests: uv run python -m pytest tests/test_overlay.py -v -> 7 passed; real-ffmpeg smoke OK — Ruling: title_filter/captions_filters take text args and fontfile is single-quoted; drawtext requires text= option and bare C\:/ path fails to parse)
Task 6: complete (tests: uv run python -m pytest tests/test_captions.py -v -> 6 passed; Ruling: transcript lines fully outside the chunk are dropped, straddling lines clamped — the plan's first test case expected an unclippable line to survive, spec intent is 'drop lines outside [0, duration]')
Task 7: complete (tests: uv run python -m pytest tests/test_postfx_api.py -v -> 3 passed; e2e smoke: captioned vertical rendered 144.06s, title visible at t=1.0, caption at t=3.0, both at seam)
Task 8: complete (tests: uv run python -m pytest tests/ -q -> 34 passed; warning wired into _do_process and _do_rerender via _frame_dims_or_zero helper)
Task 9: complete (npm run build -> succeeded, 47 modules; PostFx.svelte + nav + gameplay_only toggle wired)
Task 10: complete (uv add faster-whisper -> imports ok; README updated; suite 34 passed; build clean)
Task 10 addendum: live server smoke - /api/fonts 200 (428 fonts, Dortmund present), POST /api/postfx 200 + job completed, /media/vertical_captioned.mp4 GET 200 (131MB). Waiting on review subagent.
Review fix pass: complete
- C1 apostrophes: drawtext now uses textfile= (two-pass unescape safe); paths with escaped drive colon must be single-quoted (bisected via ffmpeg). Regression: test_escape_drawtext_survives_quoted_context.
- C2 splice: _splice_overlay branches on filter shape (setsar=1[v] vs a=0[v];). Regression: 4 shape tests + real-ffmpeg segmented captioned render.
- C3 cache: gameplay_only + loudnorm_enabled added to export_sig. Regression: 2 sig tests.
- NEW BUG found post-C2: ',label,loudnorm' is an illegal graph (label ends chain, loudnorm input unbound) - concat now chains loudnorm inline. Regression: 2 real-ffmpeg segmented renders.
- I1 captions: remap_windows_to_output intersects/shifts windows through kept segments. Regression: 4 tests.
- I2 chat check: fixed panel-edge rows (0-5/474-479), skips gameplay_only + frame_h=0. Regression: 3 tests.
- I3 Svelte sync: last-seen-prop guard; captions checkbox can turn off, title clearable. M2/M3/M4/M5 also fixed (DEFAULT_SETTINGS keys, font clearable, captioned reset, basename in status).
Suite: 49 passed. E2E verified visually in both modes with apostrophes + segment remap.
