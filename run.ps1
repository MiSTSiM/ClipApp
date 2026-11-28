<#
.SYNOPSIS
    Launch the ClipApp Twitch clip pipeline.

.DESCRIPTION
    Verifies the prerequisites are present, ensures the Ollama service is
    running, builds the Svelte frontend on first run, then starts the FastAPI
    server via `uv run`. The UI opens at http://127.0.0.1:7860 in your default
    browser.

    Re-runs are safe. If the app is already running it will fail to bind
    port 7860 - close the previous instance first.
#>

$ErrorActionPreference = 'Stop'

function Write-Step  { param($msg) Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Write-Ok    { param($msg) Write-Host "    OK  $msg" -ForegroundColor Green }
function Write-Warn2 { param($msg) Write-Host "    !!  $msg" -ForegroundColor Yellow }
function Write-Note  { param($msg) Write-Host "    ... $msg" -ForegroundColor Gray }

function Test-Command { param([string]$Name) [bool](Get-Command $Name -ErrorAction SilentlyContinue) }

function Require {
    param([string]$Name, [string]$Hint)
    if (-not (Test-Command $Name)) {
        Write-Warn2 "`'$Name`' not found on PATH."
        Write-Warn2 "Open a fresh terminal (PATH updates need a new session), or run .\setup.ps1 first."
        if ($Hint) { Write-Warn2 "Hint: $Hint" }
        throw "missing prerequisite: $Name"
    }
    Write-Ok "$Name found"
}

Write-Host "=== ClipApp launcher ===" -ForegroundColor White

# 1. Prerequisites
Write-Step "Checking prerequisites"
Require "uv"     "install with  winget install --id astral-sh.uv -e"
Require "yt-dlp" "install with  winget install --id yt-dlp.yt-dlp -e"
Require "ffmpeg" "comes with the yt-dlp winget package, or: winget install --id yt-dlp.FFmpeg -e"
Require "ollama" "install with  winget install --id Ollama.Ollama -e"

# 2. Make sure Ollama's API is up (it normally runs as a background service
#    after install, but if you've rebooted or killed it, start it again).
Write-Step "Ollama service"
# Probe 127.0.0.1 explicitly: Ollama binds IPv4 only, but on Windows
# "localhost" can resolve to IPv6 ::1 first, making the probe fail even
# when the server is running.
$ollamaApi = "http://127.0.0.1:11434/api/version"

function Test-OllamaApi {
    try {
        $r = Invoke-WebRequest -Uri $ollamaApi -UseBasicParsing -TimeoutSec 3 -ErrorAction Stop
        return ($r.StatusCode -eq 200)
    } catch { return $false }
}

if (Test-OllamaApi) {
    Write-Ok "Ollama API already running"
} else {
    Write-Note "starting ollama serve in background ..."
    Start-Process -WindowStyle Hidden -FilePath "ollama" -ArgumentList "serve"
    $ok = $false
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 1
        if (Test-OllamaApi) { $ok = $true; break }
    }
    if ($ok) { Write-Ok "Ollama API started" }
    else { throw "Ollama API did not respond on $ollamaApi within 60s" }
}

# 3. Sync deps if the venv is missing or out of date (fast when already synced).
Write-Step "Python deps"
& uv sync --quiet
if ($LASTEXITCODE -ne 0) { throw "uv sync failed" }
Write-Ok "deps ready"

# 4. Build the Svelte frontend on first run (or when it has never been built).
Write-Step "Frontend"
$frontendDir = Join-Path $PSScriptRoot "frontend"
if (-not (Test-Path (Join-Path $frontendDir "dist\index.html"))) {
    Require "npm" "install Node.js LTS:  winget install --id OpenJS.NodeJS.LTS -e"
    Write-Note "building the Svelte UI (first run only) ..."
    Push-Location $frontendDir
    try {
        & npm install --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw "npm install failed" }
        & npm run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build failed" }
    } finally {
        Pop-Location
    }
    Write-Ok "frontend built"
} else {
    Write-Ok "frontend already built"
}

# 5. Launch the app.
Write-Step "Starting FastAPI server"
Write-Host "    URL: http://127.0.0.1:7860 (opens automatically in your browser)"
Write-Host "    Press Ctrl+C in this window to stop."
& uv run python -u server.py
