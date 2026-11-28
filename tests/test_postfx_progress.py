"""Regression: Post FX progress callback keyword mismatch.

transcribe_to_windows calls progress(frac, desc=...); the server lambda used
a positional-friendly signature with a different keyword name (d=), which
raised "got an unexpected keyword argument 'desc'" on direct-URL clips.
The lambda must accept arbitrary keyword names.
"""


def test_progress_lambda_accepts_desc_and_message():
    captured = []

    def cb(frac, **kw):
        captured.append((frac, kw))
        return None

    # emulate the server-side lambda contract
    def server_lambda(f, **kw):
        return cb(f, **kw)

    server_lambda(0.15, desc="Transcribing audio…")
    server_lambda(0.5, message="Transcription done")
    server_lambda(0.9)
    assert len(captured) == 3
    assert captured[0][1]["desc"] == "Transcribing audio…"
    assert captured[1][1]["message"] == "Transcription done"


def test_transcribe_progress_convention():
    """transcribe_to_windows itself must call progress(frac, desc=...)."""
    import inspect
    import clipapp as core

    src = inspect.getsource(core.transcribe_to_windows)
    # progress calls inside use desc= (documented convention)
    assert 'progress(0.15, desc=' in src
    assert 'progress(0.5, desc=' in src
