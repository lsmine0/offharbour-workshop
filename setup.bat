@echo off
setlocal
set "HERE=%~dp0"
where python3.11 >nul 2>nul
if %errorlevel%==0 ( set "PY=python3.11" ) else ( set "PY=python" )
echo [setup] using interpreter: %PY%
"%PY%" -m venv "%HERE%\.venv"
call "%HERE%\.venv\Scripts\activate.bat"
python -m pip install --upgrade pip wheel setuptools
python -m pip install -r "%HERE%requirements.txt"
echo [setup] done. Launch with: run.bat
