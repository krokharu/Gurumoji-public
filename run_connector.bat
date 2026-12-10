@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Complete the existing setup before starting Gurumoji Connector.
  exit /b 1
)
".venv\Scripts\python.exe" scripts\connector.py
exit /b %ERRORLEVEL%
