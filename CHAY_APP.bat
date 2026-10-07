@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    py -3.11 -m venv .venv
    if errorlevel 1 (
        echo Can cai Python 3.11, hoac tao venv theo README.md.
        pause
        exit /b 1
    )
    .venv\Scripts\python.exe -m pip install -r requirements.txt
    if errorlevel 1 (
        pause
        exit /b 1
    )
)
.venv\Scripts\python.exe main.py
if errorlevel 1 pause
