@echo off
setlocal
set "HERE=%~dp0"
if not exist "%HERE%\.venv" (
    echo [run] no .venv found - run setup.bat first.
    exit /b 1
)
call "%HERE%\.venv\Scripts\activate.bat"
python -m tank_workshop %*
