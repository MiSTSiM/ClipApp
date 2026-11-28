"""Launcher and entrypoints must stay importable — pytest never imports
app.py directly, so an indentation slip shipped once and bricked run.bat."""


def test_launcher_imports():
    import app  # noqa: F401


def test_all_root_modules_import():
    import importlib
    for name in ("clipapp", "uploader", "server", "vodfinder"):
        importlib.import_module(name)
