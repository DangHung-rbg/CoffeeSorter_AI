@echo off
title QUAY VIDEO - KHONG DONG CUA SO NAY KHI DANG GHI
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Can chay CHAY_APP.bat it nhat 1 lan de tao moi truong Python.
    pause
    exit /b 1
)
set "PY=.venv\Scripts\python.exe"
"%PY%" -c "import sys" >nul 2>nul
if errorlevel 1 (
    rem Windows (Smart App Control) co the chan python.exe trong .venv. Khi do chay bang Python goc;
    rem thu vien van lay tu .venv nen app chay y nhu cu.
    set "PY=%APPDATA%\uv\python\cpython-3.11-windows-x86_64-none\python.exe"
    set "PYTHONPATH=%~dp0.venv\Lib\site-packages"
)
"%PY%" "quay_video.py"
if not "%errorlevel%"=="0" (
    echo Chuong trinh dung bat thuong, ma loi %errorlevel%. Hay chup man hinh nay.
    pause
)
