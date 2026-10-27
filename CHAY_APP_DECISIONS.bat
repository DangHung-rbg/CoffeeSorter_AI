@echo off
rem App chinh tu 27/10/2026: chay app voi camera that va o "Gui crop" cua nhanh shadow Decisions (README muc 10).
rem Key duoc hoi luc chay va chi nam trong cua so nay. Bo trong key = chay y nhu CHAY_APP.bat.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\chay_app_decisions.ps1"
