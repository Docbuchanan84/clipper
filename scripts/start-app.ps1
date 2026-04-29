$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$existing = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($existing) {
    Write-Host "Clipper is already running at http://127.0.0.1:8000"
    Start-Process "http://127.0.0.1:8000"
    return
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "The 'uv' command was not found. Install uv or run this app from Codex once to restore dependencies."
    exit 1
}

$requiredTools = @(
    (Join-Path $root "tools\yt-dlp\yt-dlp.exe"),
    (Join-Path $root "tools\ffmpeg\bin\ffmpeg.exe"),
    (Join-Path $root "tools\mpv\mpv.exe")
)
$missingTools = $requiredTools | Where-Object { -not (Test-Path -LiteralPath $_) }
if ($missingTools) {
    Write-Host "Installing Clipper media tools..."
    & (Join-Path $root "scripts\install-dependencies.ps1")
}

if (-not (Test-Path -LiteralPath (Join-Path $root ".venv"))) {
    Write-Host "Creating local Python environment..."
    uv sync
}

Write-Host "Starting Clipper at http://127.0.0.1:8000"
Write-Host "Keep this window open while using the app. Close it or run Stop Clipper.bat to stop the server."
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
