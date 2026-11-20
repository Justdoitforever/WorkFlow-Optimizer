@echo off
rem Stop the live server started by scripts\start-live.cmd (the supervisor and its apps).
setlocal
where uv >nul 2>nul || set "PATH=%USERPROFILE%\.local\bin;%PATH%"
uv run --no-project --python 3.12 python "%~dp0live_server.py" --home "%~dp0.." --stop
endlocal
