<#
.SYNOPSIS
    End-to-end setup for the ClipApp Twitch clip pipeline on Windows.
    Idempotent: safe to re-run. Skips anything already installed.

.DESCRIPTION
    Installs, in order:
      1. winget (App Installer)            - the package manager itself
      2. uv (astral-sh.uv)                 - Python env + dep manager
      3. yt-dlp (yt-dlp.yt-dlp)            - Twitch clip downloader
         -> pulls in FFmpeg + Deno as winget dependencies automatically
      4. Ollama (Ollama.Ollama)            - local LLM runtime (CUDA via your NVIDIA driver)
      5. Ollama models:
           qwen2.5:3b-instruct  (~2 GB, text/parser)
      6. Node.js (OpenJS.NodeJS.LTS)      - builds the Svelte frontend
      7. Python deps via `uv sync`         - fastapi, uvicorn, onnxruntime, numpy, pillow, openai, plyer
      8. Svelte UI build (`npm install && npm run build` in frontend/)

    After it finishes, run the app with:  .\run.ps1

.NOTES
    Target: Windows 10 22H2+ / Windows 11, NVIDIA RTX 3060 Ti (8 GB),
    recent NVIDIA Game Ready driver (551.61+). No separate CUDA toolkit
    needed - Ollama's Windows build links against the display driver.
    No Administrator required for any step.
#>

# --- hard fail on any error so we don't silently skip a step ---
$ErrorActionPreference = 'Stop'

function Write-Step  { param($msg) Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Write-Ok    { param($msg) Write-Host "    OK  $msg" -ForegroundColor Green }
function Write-Note  { param($msg) Write-Host "    ... $msg" -ForegroundColor DarkGray }
function Write-Warn2 { param($msg) Write-Host "    !!  $msg" -ForegroundColor Yellow }

function Test-Command {
    param([string]$Name)
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

function Ensure-Winget {
    Write-Step "winget (App Installer)"
    if (Test-Command winget) {
        Write-Ok "winget already available"
        return
    }
    Write-Warn2 "winget not found. Install 'App Installer' from the Microsoft Store, then re-run this script."
    Write-Warn2 "  https://apps.microsoft.com/store/detail/app-installer/9NBLGGH4NNSN"
    throw "winget is required. Install App Installer and re-run."
}

function Ensure-WingetPackage {
    param(
        [string]$Id,
        [string]$TestExe,        # command used to verify presence
        [string]$DisplayName
    )
    if (Test-Command $TestExe) {
        Write-Ok "$DisplayName already installed"
        return
    }
    Write-Note "installing $DisplayName ($Id) via winget ..."
    winget install --id $Id -e --silent `
        --accept-package-agreements --accept-source-agreements
    if (-not (Test-Command $TestExe)) {
        # winget modifies PATH for new sessions only; the current shell
        # may not see it yet. Tell the user and continue.
        Write-Warn2 "$DisplayName installed but not on PATH in this session."
        Write-Warn2 "This is normal. Re-open this terminal after the script finishes."
    } else {
        Write-Ok "$DisplayName installed"
    }
}

function Ensure-OllamaRunning {
    Write-Step "Ollama service"
    if (-not (Test-Command ollama)) {
        Write-Warn2 "ollama command not on PATH in this session."
        Write-Warn2 "Re-open this terminal after setup completes, then run:  ollama pull qwen2.5:3b-instruct"
        return $false
    }
    # Probe the API; if down, start it.
    $probe = $null
    try {
        $probe = Invoke-WebRequest -Uri "http://127.0.0.1:11434/api/version" `
            -UseBasicParsing -TimeoutSec 3 -ErrorAction Stop
    } catch {}
    if ($probe -and $probe.StatusCode -eq 200) {
        Write-Ok "Ollama API already running"
        return $true
    }
    Write-Note "starting ollama serve in background ..."
    Start-Process -WindowStyle Hidden -FilePath "ollama" -ArgumentList "serve"
    # Wait up to 30s for the API to come up.
    $ok = $false
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 1
        try {
            $probe = Invoke-WebRequest -Uri "http://127.0.0.1:11434/api/version" `
                -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
            if ($probe.StatusCode -eq 200) { $ok = $true; break }
        } catch {}
    }
    if ($ok) { Write-Ok "Ollama API started" } else { Write-Warn2 "Ollama API did not respond in 60s" }
    return $ok
}

function Ensure-OllamaModel {
    param([string]$Model)
    if (-not (Test-Command ollama)) {
        Write-Warn2 "skip pull $Model (ollama not on PATH in this session)"
        return
    }
    # `ollama list` exits 0 and prints installed models.
    $list = & ollama list 2>$null
    if ($LASTEXITCODE -eq 0 -and $list -match [regex]::Escape($Model)) {
        Write-Ok "$Model already pulled"
        return
    }
    Write-Note "pulling $Model (this can take a while on first run) ..."
    & ollama pull $Model
    if ($LASTEXITCODE -ne 0) {
        Write-Warn2 "ollama pull $Model failed. Run it manually after setup:  ollama pull $Model"
    } else {
        Write-Ok "$Model pulled"
    }
}

function Ensure-PythonDeps {
    Write-Step "Python dependencies (uv sync)"
    if (-not (Test-Command uv)) {
        Write-Warn2 "uv not on PATH in this session. Re-open terminal, then run:  uv sync"
        return
    }
    & uv sync
    if ($LASTEXITCODE -ne 0) {
        throw "uv sync failed. See output above."
    }
    Write-Ok "Python deps installed into .venv"
}

function Ensure-Frontend {
    Write-Step "Svelte frontend"
    if (-not (Test-Command npm)) {
        Write-Warn2 "npm not on PATH in this session. Re-open terminal, then run:"
        Write-Warn2 "    cd frontend; npm install; npm run build"
        return
    }
    $frontendDir = Join-Path $PSScriptRoot "frontend"
    Push-Location $frontendDir
    try {
        & npm install --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { Write-Warn2 "npm install failed"; return }
        & npm run build
        if ($LASTEXITCODE -ne 0) { Write-Warn2 "npm run build failed"; return }
        Write-Ok "frontend built into frontend/dist"
    } finally {
        Pop-Location
    }
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
Write-Host "=== ClipApp setup (Windows) ===" -ForegroundColor White
Write-Host "Target: Windows 10 22H2+ / 11, NVIDIA RTX 3060 Ti, recent Game Ready driver."
Write-Host "No Administrator required. Safe to re-run."

Ensure-Winget

Write-Step "uv (Python env manager)"
Ensure-WingetPackage -Id "astral-sh.uv" -TestExe "uv" -DisplayName "uv"

Write-Step "yt-dlp + FFmpeg + Deno"
# yt-dlp's winget package declares FFmpeg and Deno as dependencies, so all
# three come in together. We verify each separately so a partial install is
# obvious on re-run.
Ensure-WingetPackage -Id "yt-dlp.yt-dlp" -TestExe "yt-dlp" -DisplayName "yt-dlp"
if (Test-Command ffmpeg) { Write-Ok "ffmpeg already on PATH" }
else {
    Write-Note "installing FFmpeg for yt-dlp ..."
    winget install --id yt-dlp.FFmpeg -e --silent `
        --accept-package-agreements --accept-source-agreements
    if (Test-Command ffmpeg) { Write-Ok "ffmpeg installed" }
    else { Write-Warn2 "ffmpeg not on PATH yet - re-open terminal after setup." }
}
if (Test-Command deno) { Write-Ok "deno already on PATH" }
else {
    Write-Note "installing Deno (yt-dlp JS runtime) ..."
    winget install --id DenoLand.Deno -e --silent `
        --accept-package-agreements --accept-source-agreements
    if (Test-Command deno) { Write-Ok "deno installed" }
    else { Write-Warn2 "deno not on PATH yet - re-open terminal after setup." }
}

Write-Step "Ollama (local LLM runtime)"
Ensure-WingetPackage -Id "Ollama.Ollama" -TestExe "ollama" -DisplayName "Ollama"
$ollamaUp = Ensure-OllamaRunning

Write-Step "Ollama models"
Ensure-OllamaModel "qwen2.5:3b-instruct"

Write-Step "Node.js (Svelte UI build)"
Ensure-WingetPackage -Id "OpenJS.NodeJS.LTS" -TestExe "node" -DisplayName "Node.js"

Ensure-PythonDeps
Ensure-Frontend

# ---------------------------------------------------------------------------
# Final verification + next steps
# ---------------------------------------------------------------------------
Write-Host "`n=== setup complete ===" -ForegroundColor Green
Write-Host "Verification (in a FRESH terminal so PATH updates take effect):"
Write-Host "    uv --version"
Write-Host "    yt-dlp --version"
Write-Host "    ffmpeg -version"
Write-Host "    ollama --version"
Write-Host "    nvidia-smi   # confirm your 3060 Ti is visible"
Write-Host ""
Write-Host "Start the app:"
Write-Host "    .\run.ps1"
Write-Host ""
if (-not $ollamaUp) {
    Write-Warn2 "Ollama was just installed. Open a NEW terminal before running .\run.ps1"
    Write-Warn2 "so the 'ollama' command is on PATH and the background service can start."
}
