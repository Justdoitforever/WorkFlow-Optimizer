@echo off
rem Start the live server: http://127.0.0.1:8050 always runs the latest origin/main.
rem Works from the main checkout or from <main checkout>-live\repo; data and .env stay in the
rem main checkout. Code runs from the clean clone in <main checkout>-live.
rem Stop it with scripts\stop-live.cmd (or close this window). See AGENTS.md, "Live server".
setlocal
where uv >nul 2>nul || set "PATH=%USERPROFILE%\.local\bin;%PATH%"
uv run --no-project --python 3.12 python "%~dp0live_server.py" %*
endlocal
