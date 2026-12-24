# WoT Tank Workshop — create venv + install dependencies (Windows PowerShell)
# Auto-detects a supported Python (3.10-3.14). Prints a clear warning and exits
# with a nonzero code when no Python is found. Set $env:PYTHON to force one.
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot

function Write-Warn([string]$msg) { Write-Host "[setup] WARNING: $msg" -ForegroundColor Yellow }
function Write-Info([string]$msg) { Write-Host "[setup] $msg" }

$py = $env:PYTHON
$pyArgs = @()
if (-not $py) {
  $candidates = @()
  foreach ( $v in @('3.14','3.13','3.12','3.11','3.10') ) {
    $candidates += @{ Name = "python$v"; Arg = @() }
    $candidates += @{ Name = 'py';      Arg = @('-3', $v) }
  }
  $candidates += @{ Name = 'python3'; Arg = @() }
  $candidates += @{ Name = 'python';  Arg = @() }
  foreach ( $c in $candidates ) {
    $ver = $null
    try { $ver = & $c.Name @($c.Arg) -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>$null } catch { $ver = $null }
    if ($ver -and $ver -match '^3\.(10|11|12|13|14)$') { $py = $c.Name; $pyArgs = $c.Arg; break }
  }
}

if (-not $py) {
  Write-Warn 'no Python 3.10-3.14 detected on this system.'
  Write-Warn 'Install Python from https://www.python.org/downloads/ (check "Add to PATH"),'
  Write-Warn 'or set $env:PYTHON to a specific interpreter, then re-run setup.ps1.'
  exit 1
}

$venv = Join-Path $here '.venv'
Write-Info "using interpreter: $py $pyArgs"
& $py @($pyArgs) -m venv $venv
if ($LASTEXITCODE -ne 0) { Write-Warn 'venv creation failed.'; exit $LASTEXITCODE }

& "$venv\Scripts\python.exe" -m pip install --upgrade pip wheel setuptools
& "$venv\Scripts\python.exe" -m pip install -r (Join-Path $here 'requirements.txt')
if ($LASTEXITCODE -ne 0) { Write-Warn 'dependency installation failed.'; exit $LASTEXITCODE }

Write-Info 'done. Virtual environment at: ' + $venv
Write-Info 'launch with: .\run.ps1'
