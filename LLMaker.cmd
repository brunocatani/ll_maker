@echo off
setlocal
cd /d "%~dp0"
set PYTHONDONTWRITEBYTECODE=1
set TEMP=%~dp0workspace\temp
set TMP=%TEMP%
if not exist "%TEMP%" mkdir "%TEMP%"
python -B -m llmaker.server %*
if errorlevel 1 pause
