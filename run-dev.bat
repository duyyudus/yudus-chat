@echo off
rem Run Yudus Chat for development: it stays open and follows your code changes.
rem
rem   run-dev.bat              the desktop window (F12 opens DevTools)
rem   run-dev.bat --browser    a browser tab instead (other options: see --help)
rem
rem Frontend changes show at once; Python changes restart the backend in a few seconds.
rem Needs uv and Node.js 22+. Uses the same chats and settings as the built app, so close
rem that first, or keep apart from it with --data-dir and --port.

setlocal EnableExtensions
cd /d "%~dp0"

where uv >nul 2>nul || (echo uv not found: https://docs.astral.sh/uv/ & goto :failed)
where npm >nul 2>nul || (echo npm not found: install Node.js 22 or newer & goto :failed)

rem Install packages the first time, and again when package-lock.json changes.
pushd frontend
fc /b package-lock.json node_modules\.installed-lock.json >nul 2>nul && goto :start
echo Installing frontend packages...
call npm ci --no-audit --no-fund || (popd & echo npm ci failed & goto :failed)
copy /y package-lock.json node_modules\.installed-lock.json >nul

:start
popd
uv run python scripts\dev.py %* || goto :failed
exit /b 0

:failed
echo.
pause
exit /b 1
