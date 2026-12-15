<#
.SYNOPSIS
    Sets up Dazzle in a local .venv on Windows (no admin rights required).
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
    powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -Extras "dev,mssql" -CreateShortcut
#>
param(
    [string]$Extras = "",
    [switch]$CreateShortcut
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $RepoRoot

function Resolve-PythonCommand {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        try {
            & py -3.13 --version | Out-Null
            return @("py", "-3.13")
        } catch {
            return @("py", "-3")
        }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        return @("python")
    }
    throw "Python 3.11+ was not found on PATH. Install Python from python.org or the Microsoft Store."
}

$pyCmd = Resolve-PythonCommand
Write-Host "[Dazzle] Using Python: $($pyCmd -join ' ')" -ForegroundColor Cyan

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "[Dazzle] Creating virtual environment (.venv)..." -ForegroundColor Cyan
    & $pyCmd[0] @($pyCmd[1..($pyCmd.Length - 1)]) -m venv .venv
}

$venvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
Write-Host "[Dazzle] Upgrading pip..." -ForegroundColor Cyan
& $venvPy -m pip install --upgrade pip | Out-Null

$installSpec = if ($Extras) { ".[$Extras]" } else { "." }
Write-Host "[Dazzle] Installing Dazzle ($installSpec)..." -ForegroundColor Cyan
& $venvPy -m pip install -e $installSpec

# Create .dazzle with owner-only NTFS ACLs so OAuth tokens and session secrets are restricted to the current user.
$dazzleDir = Join-Path $RepoRoot ".dazzle"
if (-not (Test-Path $dazzleDir)) {
    New-Item -ItemType Directory -Path $dazzleDir | Out-Null
}
try {
    & icacls $dazzleDir /inheritance:r /grant:r "$($env:USERNAME):(OI)(CI)F" | Out-Null
} catch {
    Write-Warning "Could not tighten ACLs on $dazzleDir (continuing)."
}

if ($CreateShortcut) {
    $desktop = [Environment]::GetFolderPath("Desktop")
    $shortcutPath = Join-Path $desktop "Dazzle Dashboard.lnk"
    $wsh = New-Object -ComObject WScript.Shell
    $sc = $wsh.CreateShortcut($shortcutPath)
    $sc.TargetPath = Join-Path $RepoRoot "start_dazzle.bat"
    $sc.WorkingDirectory = $RepoRoot
    $sc.Description = "Launch Dazzle Personal Dashboard"
    $sc.Save()
    Write-Host "[Dazzle] Desktop shortcut created at $shortcutPath" -ForegroundColor Green
}

Write-Host ""
Write-Host "[Dazzle] Setup complete! Run .\start_dazzle.bat or:" -ForegroundColor Green
Write-Host "    .venv\Scripts\dazzle --config dashboard.yaml --open" -ForegroundColor Yellow
