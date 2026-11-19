<#
.SYNOPSIS
  Start the Equity Research Workbench on Windows, then open http://127.0.0.1:8050 (or ERW_PORT).
  Run setup first (setup.cmd or scripts\setup.ps1).
#>
$ErrorActionPreference = "Stop"
Set-Location (Resolve-Path (Join-Path $PSScriptRoot ".."))
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    $env:Path = "$HOME\.local\bin;$env:Path"
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Write-Host "uv not found. Run setup.cmd (or scripts\setup.ps1) first." -ForegroundColor Yellow
        exit 1
    }
}
$env:PYTHONUTF8 = "1"  # UTF-8 everywhere, whatever the Windows language setting
Write-Host "Starting the app. Open http://127.0.0.1:8050 in your browser. Press Ctrl+C to stop." -ForegroundColor Cyan
uv run python -m app
