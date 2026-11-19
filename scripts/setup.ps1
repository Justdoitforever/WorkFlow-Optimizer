<#
.SYNOPSIS
  One-time setup for the Equity Research Workbench on Windows.

.DESCRIPTION
  1. Checks for uv (Python package manager); offers to install it with the official installer.
  2. Installs Python 3.12 (if needed) and the dependencies with `uv sync`.
  3. Creates .env from .env.example and asks for your SEC contact (name + email) and analyst name.

  Run from anywhere:  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
  Or double-click setup.cmd in the repo folder.

.PARAMETER Light
  Skip the optional earnings-call sentiment model (torch + transformers, a multi-GB download).

.PARAMETER SecUserAgent
  Name and email for SEC EDGAR, e.g. "Jane Doe jane@example.com". Skips the prompt.

.PARAMETER Analyst
  Name recorded on approvals. Skips the prompt.

.PARAMETER NonInteractive
  Never prompt (for scripted installs). Missing values stay empty.
#>
param(
    [switch]$Light,
    [string]$SecUserAgent = "",
    [string]$Analyst = "",
    [switch]$NonInteractive
)
$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $Root
Write-Host "Equity Research Workbench setup in $Root" -ForegroundColor Cyan

function Ask([string]$Question) {
    if ($NonInteractive) { return "" }
    return (Read-Host $Question).Trim()
}

# ---------------------------------------------------------------- 1. uv
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "uv (the Python package manager this project uses) is not installed."
    $answer = Ask "Install it now with the official installer from astral.sh? [y/N]"
    if ($answer -match '^(y|yes)$') {
        powershell -NoProfile -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex"
        $env:Path = "$HOME\.local\bin;$env:Path"
    }
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Write-Host "Install uv from https://docs.astral.sh/uv/getting-started/installation/ and run setup again." -ForegroundColor Yellow
        exit 1
    }
}
Write-Host ("uv: " + (uv --version))

# ---------------------------------------------------------------- 2. Python + dependencies
$syncArgs = @("sync")
if ($Light) { $syncArgs += @("--no-group", "sentiment") }
Write-Host ("Installing dependencies: uv " + ($syncArgs -join " ") + "  (first run can take a few minutes)")
& uv @syncArgs
if ($LASTEXITCODE -ne 0) { throw "uv sync failed" }

# pip-system-certs breaks model downloads on Windows; remove it if a dependency pulled it in.
# (Windows PowerShell 5.1 turns a native command's stderr into an error under "Stop", so relax it here.)
$ErrorActionPreference = "Continue"
$installed = @(& uv pip list 2>$null) -match '^pip-system-certs\s'
if ($installed) { & uv pip uninstall pip-system-certs 2>$null | Out-Null; Write-Host "Removed pip-system-certs." }
$ErrorActionPreference = "Stop"

# ---------------------------------------------------------------- 3. .env
$envFile = Join-Path $Root ".env"
if (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $Root ".env.example") $envFile
    Write-Host "Created .env from .env.example"
}
$text = [IO.File]::ReadAllText($envFile)

function Get-EnvValue([string]$Key) {
    # [ \t] and [^\r\n], not \s: \s also matches line breaks and would read the next line as the value
    $m = [regex]::Match($text, "(?m)^[ \t]*$Key[ \t]*=[ \t]*([^\r\n]*?)[ \t]*\r?$")
    if ($m.Success) { return $m.Groups[1].Value.Trim('"', "'") } else { return "" }
}
function Set-EnvValue([string]$Key, [string]$Value) {
    $line = "$Key=`"$Value`""
    $pattern = "(?m)^[ \t]*#?[ \t]*$Key[ \t]*=[^\r\n]*"
    if ([regex]::IsMatch($text, $pattern)) {
        # Regex.Replace(input, replacement, count): first match only; '$' escaped for .NET replacement syntax
        $script:text = ([regex]$pattern).Replace($text, $line.Replace('$', '$$'), 1)
    } else {
        $script:text = $text.TrimEnd() + "`r`n$line`r`n"
    }
}

if (-not (Get-EnvValue "ERW_SEC_USER_AGENT")) {
    if (-not $SecUserAgent) {
        Write-Host ""
        Write-Host "SEC EDGAR asks every client for a name and contact email (it is sent to SEC with each request"
        Write-Host "and stored only in your local .env). Without it, 10-K text cannot be downloaded."
        $SecUserAgent = Ask "Your name and email, e.g. Jane Doe jane@example.com (Enter to skip)"
    }
    if ($SecUserAgent) { Set-EnvValue "ERW_SEC_USER_AGENT" $SecUserAgent }
}
if (-not (Get-EnvValue "ERW_ANALYST")) {
    if (-not $Analyst) { $Analyst = Ask "Name to record on your approvals (Enter for 'analyst')" }
    if ($Analyst) { Set-EnvValue "ERW_ANALYST" $Analyst }
}
[IO.File]::WriteAllText($envFile, $text, (New-Object System.Text.UTF8Encoding $false))

Write-Host ""
Write-Host "Setup complete. Start the app with run.cmd (double-click) or:" -ForegroundColor Green
Write-Host "  powershell -ExecutionPolicy Bypass -File scripts\run.ps1"
