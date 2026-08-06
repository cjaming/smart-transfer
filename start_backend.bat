@echo off
cd /d "%~dp0backend"

set VENV_PYTHON=%~dp0backend\.venv\Scripts\python.exe

if exist "%VENV_PYTHON%" (
    "%VENV_PYTHON%" app.py
) else (
    echo [warn] backend\.venv not found, falling back to system python
    python app.py
)

pause
