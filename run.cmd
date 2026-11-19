@echo off
rem Double-click to start the Equity Research Workbench (Windows), then open http://127.0.0.1:8050
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\run.ps1" %*
pause
