@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0venv\Scripts\pythonw.exe" (
  start "" "%~dp0venv\Scripts\pythonw.exe" "%~dp0launcher.py"
  exit /b 0
)
"%~dp0venv\Scripts\python.exe" "%~dp0launcher.py"
if errorlevel 1 pause
