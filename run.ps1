# Launch the WoT Tank Workshop desktop app from the local virtualenv.
$here = $PSScriptRoot
if (-not (Test-Path "$here\.venv")) {
    Write-Host "[run] no .venv found - run setup.ps1 first." -ForegroundColor Red
    exit 1
}
& "$here\.venv\Scripts\Activate.ps1"
python -m tank_workshop @args
