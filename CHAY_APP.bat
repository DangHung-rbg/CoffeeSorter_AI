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
set "PY=.venv\Scripts\python.exe"
"%PY%" -c "import sys" >nul 2>nul
if errorlevel 1 (
    rem Windows (Smart App Control) co the chan python.exe trong .venv. Khi do chay bang Python goc;
    rem thu vien van lay tu .venv nen app chay y nhu cu.
    set "PY=%APPDATA%\uv\python\cpython-3.11-windows-x86_64-none\python.exe"
    set "PYTHONPATH=%~dp0.venv\Lib\site-packages"
)
"%PY%" "main.py"
if errorlevel 1 pause
