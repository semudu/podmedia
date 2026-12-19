<#
.SYNOPSIS
  PodMedia One-Line Windows Installer (PowerShell 5.1+)
.EXAMPLE
  irm https://raw.githubusercontent.com/semudu/podmedia/main/scripts/install.ps1 | iex
#>
param(
    [string]$InstallDir = $(Join-Path $env:USERPROFILE "podmedia"),
    [string]$RepoUrl = "https://github.com/semudu/podmedia.git",
    [switch]$NonInteractive,
    [switch]$SkipLaunch
)

$ErrorActionPreference = "Stop"

Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "  PodMedia - Windows One-Line Installer" -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan

function Refresh-SessionPath {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machine;$user"
}

function Ensure-Tool {
    param([string]$Cmd, [string]$WingetId, [string]$Label)
    if (Get-Command $Cmd -ErrorAction SilentlyContinue) {
        Write-Host " [OK] $Label detected." -ForegroundColor Green
        return $true
    }
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Host " [!] $Label missing and winget unavailable. Please install $Label manually." -ForegroundColor Yellow
        return $false
    }
    Write-Host " [+] Installing $Label via winget ($WingetId)..." -ForegroundColor Yellow
    winget install --id $WingetId --exact --accept-source-agreements --accept-package-agreements
    Refresh-SessionPath
    return [bool](Get-Command $Cmd -ErrorAction SilentlyContinue)
}

if (-not (Ensure-Tool -Cmd "git" -WingetId "Git.Git" -Label "Git")) { exit 1 }
if (-not (Ensure-Tool -Cmd "python" -WingetId "Python.Python.3.11" -Label "Python 3.11")) { exit 1 }

$hasPodman = [bool](Get-Command "podman" -ErrorAction SilentlyContinue)
$hasDocker = [bool](Get-Command "docker" -ErrorAction SilentlyContinue)
if (-not $hasPodman -and -not $hasDocker) {
    $ans = Read-Host "Podman or Docker not found. Install Podman via winget now? [Y/n]"
    if ($ans -eq "" -or $ans -match "^[Yy]") {
        Ensure-Tool -Cmd "podman" -WingetId "RedHat.Podman" -Label "Podman" | Out-Null
    }
}

if (-not (Test-Path (Join-Path $InstallDir ".git"))) {
    Write-Host " [+] Cloning PodMedia into $InstallDir..." -ForegroundColor Cyan
    git clone $RepoUrl $InstallDir
} else {
    Write-Host " [i] Existing repository detected at $InstallDir; updating fast-forward..." -ForegroundColor Cyan
    Push-Location $InstallDir
    try { git pull --ff-only } catch { Write-Host " [i] Skipped git pull (local changes present)." -ForegroundColor Yellow }
    Pop-Location
}

Push-Location $InstallDir
try {
    Write-Host " [+] Running PodMedia setup..." -ForegroundColor Cyan
    if ($NonInteractive) {
        python setup.py --non-interactive --json | Out-Null
    } else {
        python setup.py | Out-Null
    }
    Write-Host " [i] Workspace initialized." -ForegroundColor Green

    if (Get-Command "podman" -ErrorAction SilentlyContinue) {
        Write-Host ""
        Write-Host " [TIP] For LAN/mobile access (Apple TV / iPhone / TV), run once as Administrator:" -ForegroundColor Yellow
        Write-Host "       $InstallDir\scripts\network\fix_plex_access.bat" -ForegroundColor Gray
    }

    if (-not $SkipLaunch) {
        Write-Host " [+] Starting PodMedia UI (http://localhost:3000)..." -ForegroundColor Green
        Start-Process -FilePath (Join-Path $InstallDir "scripts\start.bat")
    }
}
finally {
    Pop-Location
}
