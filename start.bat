@echo off
rem Starts the FCT vision app for the WLC board. Needs the phone camera (Iriun) connected first.
cd /d "%~dp0"
.venv\Scripts\python.exe -m vision app --variant-dir variants/wlc_live
pause
