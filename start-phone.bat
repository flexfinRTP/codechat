@echo off
setlocal
cd /d "%~dp0"
"%~dp0venv\Scripts\python.exe" -u "%~dp0phone_app.py"
if errorlevel 1 pause
