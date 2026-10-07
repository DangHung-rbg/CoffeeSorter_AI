@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Hay chep 2 file KIEM_TRA_CAMO.bat va kiem_tra_camo.py vao cung thu muc voi main.py va CHAY_APP.bat.
    echo Can chay CHAY_APP.bat it nhat 1 lan de tao moi truong Python.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" "kiem_tra_camo.py"
if errorlevel 1 pause
