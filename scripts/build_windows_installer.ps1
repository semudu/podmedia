# PodMedia Windows One-Click Installer Build Script
# Builds a standalone PodMedia executable (bundled Python, zero Python prerequisite) via PyInstaller.
# Stages ONLY clean compose files & *.example templates so personal tokens/databases/configs are NEVER bundled.

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "  PodMedia - Building Standalone Windows Package" -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan

python -m pip install --upgrade pyinstaller pystray pillow watchdog | Out-Null

$Staging = Join-Path $Root "build\staging_services"
if (Test-Path $Staging) { Remove-Item -Recurse -Force $Staging }
New-Item -ItemType Directory -Path $Staging | Out-Null

try {
    $ServicesSrc = Join-Path $Root "services"
    Get-ChildItem -Path $ServicesSrc -Recurse -File | Where-Object {
        $_.Name -eq "compose.yaml" -or $_.Name -eq "podman-compose.yml" -or $_.Name -like "*.example"
    } | ForEach-Object {
        $Rel = $_.FullName.Substring($ServicesSrc.Length).TrimStart('\', '/')
        $Dest = Join-Path $Staging $Rel
        $DestDir = Split-Path -Parent $Dest
        if (-not (Test-Path $DestDir)) { New-Item -ItemType Directory -Path $DestDir -Force | Out-Null }
        Copy-Item $_.FullName $Dest -Force
    }

    python -m PyInstaller `
        --noconfirm `
        --clean `
        --windowed `
        --name "PodMedia" `
        --icon "app\favicon.ico" `
        --add-data "app\index.html;app" `
        --add-data "app\favicon.svg;app" `
        --add-data "app\favicon.ico;app" `
        --add-data "app\apple-touch-icon.png;app" `
        --add-data "app\manifest.webmanifest;app" `
        --add-data "app\web;app\web" `
        --add-data "build\staging_services;services" `
        --add-data "config.properties.example;." `
        --add-data "VERSION;." `
        --add-data "versions.json;." `
        --hidden-import "pystray._win32" `
        --hidden-import "providers.plex_provider" `
        --hidden-import "providers.jellyfin_provider" `
        --paths "app" `
        "app\app.py"

    Write-Host "[✓] Standalone bundle built cleanly in: $Root\dist\PodMedia\PodMedia.exe" -ForegroundColor Green
}
finally {
    if (Test-Path $Staging) { Remove-Item -Recurse -Force $Staging }
}
