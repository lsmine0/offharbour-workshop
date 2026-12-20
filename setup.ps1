# WoT Tank Workshop — create venv + install dependencies (Windows PowerShell)
$here = $PSScriptRoot
$py = if (Get-Command python3.11 -ErrorAction SilentlyContinue) { "python3.11" } else { "python" }
Write-Host "[setup] using interpreter: $py"
& $py -m venv "$here\.venv"
& "$here\.venv\Scripts\Activate.ps1"
python -m pip install --upgrade pip wheel setuptools
python -m pip install -r "$here\requirements.txt"
Write-Host "[setup] done. Launch with: .\run.ps1"
