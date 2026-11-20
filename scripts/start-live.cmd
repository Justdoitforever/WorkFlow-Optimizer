@echo off
rem Start the live server: http://127.0.0.1:8050 always runs the latest origin/main.
rem Code runs from a clean clone in <this checkout>-live; data and .env stay in this checkout.
rem Stop it with scripts\stop-live.cmd (or close this window). See AGENTS.md, "Live server".
setlocal
set "HOME_DIR=%~dp0.."
where uv >nul 2>nul || set "PATH=%USERPROFILE%\.local\bin;%PATH%"
uv run --no-project --python 3.12 python "%~dp0live_server.py" --home "%HOME_DIR%" %*
endlocal
