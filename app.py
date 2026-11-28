"""ClipApp native window launcher.

Starts the FastAPI server (server.py) in a background thread, then opens a
native desktop window (pywebview / Edge WebView2) pointing at it. Closing the
window closes the app; if a render is still running, a confirmation dialog
offers to kill the in-flight encodes first — the standard project-app pattern.

Double-click run.bat (which runs `uv run python app.py`), or run
`uv run python app.py` from a terminal. A console window shows server logs.
"""
import os
import socket
import subprocess
import sys
import threading
import time

import webview  # type: ignore

import server


HOST = "127.0.0.1"
PORT = 7860
URL = f"http://{HOST}:{PORT}"
ICON = "iconimage.ico"
WIDTH, HEIGHT = 1280, 860


def _port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _start_server() -> None:
    """Run uvicorn in a daemon thread (dies with the process on close)."""
    import uvicorn

    # The native window IS the UI; don't also pop a browser tab. server.py's
    # browser auto-open is opt-in (CLIPAPP_BROWSER=1) and we're not that mode.
    os.environ.pop("CLIPAPP_BROWSER", None)
    uvicorn.run(server.app, host=HOST, port=PORT, log_level="info")


def _already_running() -> bool:
    """True when a previous ClipApp instance is still serving on the port."""
    return _port_open(HOST, PORT)


def _kill_stale_instance() -> bool:
    """Force-close a stale server holding our port.

    run.bat must ALWAYS yield a fresh instance. If the port is occupied —
    by an orphaned server whose window/console is already gone — killing
    every python process serving this port is the only reliable move on
    Windows (the orphan may be detached from any console, so there is no
    window to close). Returns True when the port is free afterwards.
    """
    try:
        import psutil  # optional
    except ImportError:
        psutil = None
    if psutil is not None:
        me = os.getpid()
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                if proc.info["pid"] == me:
                    continue
                cl = " ".join(proc.info["cmdline"] or [])
                if "python" in (proc.info["name"] or "").lower() and (
                    "server.py" in cl or "app.py" in cl
                ):
                    proc.kill()
                    print(f"[app] killed stale instance pid {proc.info['pid']}")
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        # Wait briefly for the port to free up.
        for _ in range(20):
            if not _port_open(HOST, PORT):
                return True
            time.sleep(0.1)
        return False
    # psutil-free fallback: PowerShell CIM query for python processes whose
    # command line runs this app's server/launcher scripts.
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        "Where-Object { $_.CommandLine -match 'server\\.py|app\\.py' } | "
        "Select-Object -ExpandProperty ProcessId"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True, text=True, timeout=15)
    for line in res.stdout.splitlines():
        pid = line.strip()
        if pid.isdigit() and int(pid) != os.getpid():
            subprocess.run(["taskkill", "/F", "/PID", pid],
                           capture_output=True)
            print(f"[app] killed stale instance pid {pid}")
    for _ in range(20):
        if not _port_open(HOST, PORT):
            return True
        time.sleep(0.1)
    return False


def _on_closing() -> bool:
    """Window close handler: confirm when a render is in flight.

    Returns True to let the window close, False to keep it open.
    """
    try:
        active = server.active_render_count()
    except Exception:
        active = 0
    if active <= 0:
        return True

    # Native OK/Cancel dialog, matching typical project software.
    result = webview.windows[0].create_confirmation_dialog(
        "ClipApp - upload or render in progress",
        "A render or upload is still processing.\nClose anyway? The "
        "in-flight work will be lost.",
    )
    if result:
        killed = server.terminate_ffmpeg_children()
        if killed:
            print(f"[app] terminated {killed} in-flight ffmpeg process(es)")
        return True
    return False


def main() -> None:
    already = _already_running()
    if already:
        # Stale instance (its window/console is likely already gone).
        # run.bat must always produce a fresh instance: kill and restart.
        print("[app] stale server on port — killing it for a fresh start")
        if not _kill_stale_instance():
            print("[app] could not free the port; attach mode", file=sys.stderr)
            already = True
        else:
            already = False
    if not already:
        t = threading.Thread(target=_start_server, daemon=True)
        t.start()
        # Wait for the server to accept connections before showing the UI.
        for _ in range(100):
            if _port_open(HOST, PORT):
                break
            time.sleep(0.1)
        else:
            print("[app] server failed to start; exiting", file=sys.stderr)
            sys.exit(1)

    window = webview.create_window(
        "ClipApp",
        URL,
        width=WIDTH,
        height=HEIGHT,
        min_size=(980, 640),
    )
    # pywebview fires `closing` before the window goes away; returning True
    # (or None) closes, False keeps the window open.
    window.events.closing += _on_closing

    def _on_closed():
        # Window is gone (user closed it, dialog or not). Guarantee the whole
        # instance dies: uvicorn runs as a daemon thread, but ffmpeg children
        # and the WebView2 runtime need explicit cleanup, and any orphaned
        # port-holder would break the next run.bat.
        try:
            killed = server.terminate_ffmpeg_children()
            if killed:
                print(f"[app] closed: terminated {killed} ffmpeg process(es)")
        except Exception:
            pass
        #WebView2 child processes die with the main process; hard-exit now.
        os._exit(0)

    window.events.closed += _on_closed

    # Window/taskbar icon where the backend supports it (EdgeChromium does).
    webview.start(icon=ICON if os.path.exists(ICON) else None)


if __name__ == "__main__":
    main()
