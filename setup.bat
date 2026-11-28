@echo off
REM Double-clickable launcher for setup.ps1.
REM Runs the PowerShell script with execution policy bypassed for this process only.
REM Re-run anytime; setup.ps1 is idempotent.

setlocal
cd /d "%~dp0"

echo Running ClipApp setup...
powershell -NoProfile -ExecutionPolicy ByPass -File "%~dp0setup.ps1"

echo.
echo === setup.ps1 finished ===
echo If everything above looks OK, open a NEW terminal (PATH updates need a new session)
echo and double-click run.bat to start the app.
echo.
pause
endlocal
