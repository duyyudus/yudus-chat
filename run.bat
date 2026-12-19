@echo off
rem Run Yudus Chat from the current source code: double-click it, no build.bat needed.
rem
rem   run.bat              the desktop window
rem   run.bat --open       a browser tab instead (any yudus-chat option works, see --help)
rem
rem Needs uv and Node.js 22+. Uses the same chats and settings as the built app.

setlocal EnableExtensions
cd /d "%~dp0"

where uv >nul 2>nul || (echo uv not found: https://docs.astral.sh/uv/ & goto :failed)
where npm >nul 2>nul || (echo npm not found: install Node.js 22 or newer & goto :failed)

rem Install packages the first time, and again when package-lock.json changes.
pushd frontend
fc /b package-lock.json node_modules\.installed-lock.json >nul 2>nul && goto :frontend
echo Installing frontend packages...
call npm ci --no-audit --no-fund || (popd & echo npm ci failed & goto :failed)
copy /y package-lock.json node_modules\.installed-lock.json >nul

:frontend
echo Updating the frontend...
call npm exec -- vite build --logLevel error || (popd & echo Frontend build failed & goto :failed)
popd

set "ARGS=%*"
if not defined ARGS set "ARGS=--app"
echo Starting Yudus Chat. Closing this console closes the app.
uv run yudus-chat %ARGS% || goto :failed
exit /b 0

:failed
echo.
pause
exit /b 1
