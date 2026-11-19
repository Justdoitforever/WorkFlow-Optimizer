@echo off
rem Double-click to set up the Equity Research Workbench (Windows). Passes options through, e.g. setup.cmd -Light
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup.ps1" %*
pause
