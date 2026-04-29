param(
    [switch]$Force
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$tools = Join-Path $root "tools"
$tempRoot = Join-Path ([IO.Path]::GetTempPath()) "clipper-deps"

New-Item -ItemType Directory -Force -Path $tools | Out-Null
New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null

function Assert-UnderTools {
    param([string]$Path)
    $resolvedTools = [IO.Path]::GetFullPath($tools)
    $resolvedPath = [IO.Path]::GetFullPath($Path)
    if (-not $resolvedPath.StartsWith($resolvedTools, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to modify path outside tools folder: $resolvedPath"
    }
}

function Reset-ToolFolder {
    param([string]$Path)
    Assert-UnderTools -Path $Path
    if ($Force -and (Test-Path -LiteralPath $Path)) {
        Remove-Item -LiteralPath $Path -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $Path | Out-Null
}

function Install-YtDlp {
    $targetDir = Join-Path $tools "yt-dlp"
    $target = Join-Path $targetDir "yt-dlp.exe"
    if ((Test-Path -LiteralPath $target) -and -not $Force) {
        Write-Host "yt-dlp already installed."
        return
    }
    Reset-ToolFolder -Path $targetDir
    Write-Host "Installing yt-dlp..."
    Invoke-WebRequest -Uri "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe" -OutFile $target
}

function Install-Mpv {
    $targetDir = Join-Path $tools "mpv"
    $target = Join-Path $targetDir "mpv.exe"
    if ((Test-Path -LiteralPath $target) -and -not $Force) {
        Write-Host "mpv already installed."
        return
    }
    Reset-ToolFolder -Path $targetDir
    Write-Host "Installing mpv..."
    $release = Invoke-RestMethod -Uri "https://api.github.com/repos/shinchiro/mpv-winbuild-cmake/releases/latest" -Headers @{ "User-Agent" = "Clipper" }
    $asset = $release.assets | Where-Object { $_.name -match "^mpv-x86_64-\d{8}-git-.*\.7z$" } | Select-Object -First 1
    if (-not $asset) {
        throw "Could not find an mpv x86_64 release asset."
    }
    $archive = Join-Path $tempRoot $asset.name
    Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $archive
    tar -xf $archive -C $targetDir
    $mpv = Get-ChildItem -LiteralPath $targetDir -Recurse -Filter "mpv.exe" | Select-Object -First 1
    if (-not $mpv) {
        throw "mpv.exe was not found after extraction."
    }
    if ($mpv.DirectoryName -ne $targetDir) {
        Get-ChildItem -LiteralPath $mpv.DirectoryName -Force | Move-Item -Destination $targetDir -Force
    }
}

function Install-Ffmpeg {
    $targetDir = Join-Path $tools "ffmpeg"
    $target = Join-Path $targetDir "bin\ffmpeg.exe"
    if ((Test-Path -LiteralPath $target) -and -not $Force) {
        Write-Host "ffmpeg already installed."
        return
    }
    Reset-ToolFolder -Path $targetDir
    Write-Host "Installing ffmpeg..."
    $archive = Join-Path $tempRoot "ffmpeg-master-latest-win64-gpl.zip"
    $extractDir = Join-Path $tempRoot "ffmpeg"
    if (Test-Path -LiteralPath $extractDir) {
        Remove-Item -LiteralPath $extractDir -Recurse -Force
    }
    Invoke-WebRequest -Uri "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip" -OutFile $archive
    Expand-Archive -LiteralPath $archive -DestinationPath $extractDir -Force
    $bin = Get-ChildItem -LiteralPath $extractDir -Recurse -Directory -Filter "bin" | Where-Object {
        Test-Path -LiteralPath (Join-Path $_.FullName "ffmpeg.exe")
    } | Select-Object -First 1
    if (-not $bin) {
        throw "ffmpeg.exe was not found after extraction."
    }
    Copy-Item -LiteralPath $bin.FullName -Destination $targetDir -Recurse -Force
}

Install-YtDlp
Install-Ffmpeg
Install-Mpv

Write-Host "Dependency setup complete."
