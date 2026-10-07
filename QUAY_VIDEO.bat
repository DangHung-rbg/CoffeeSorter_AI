@echo off
title QUAY VIDEO - KHONG DONG CUA SO NAY KHI DANG GHI
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Can chay CHAY_APP.bat it nhat 1 lan de tao moi truong Python.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" "quay_video.py"
if not "%errorlevel%"=="0" (
    echo Chuong trinh dung bat thuong, ma loi %errorlevel%. Hay chup man hinh nay.
    pause
)
