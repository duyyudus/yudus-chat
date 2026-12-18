@echo off
rem Build Yudus Chat for Windows into dist\Yudus Chat (no installer: run it from there).
rem
rem   build.bat
rem
rem   dist\Yudus Chat\yudus-chat.exe           the standalone desktop app (its own window)
rem   dist\Yudus Chat\yudus-chat-browser.exe   serves the app for a browser tab (--help for options)
rem
rem Needs uv and Node.js 22+. Copy or move the whole "Yudus Chat" folder anywhere you like;
rem chats and settings are kept apart, in %LOCALAPPDATA%\yudus-chat.

setlocal EnableExtensions
cd /d "%~dp0"

where uv >nul 2>nul || (echo uv not found: https://docs.astral.sh/uv/ & exit /b 1)
where npm >nul 2>nul || (echo npm not found: install Node.js 22 or newer & exit /b 1)

echo.
echo === [1/2] Frontend
pushd frontend
call npm ci --no-audit --no-fund || (popd & echo npm ci failed & exit /b 1)
call npm run build || (popd & echo Frontend build failed & exit /b 1)
popd

echo.
echo === [2/2] App (PyInstaller)
uv sync --group build || (echo uv sync failed & exit /b 1)
uv run --group build pyinstaller --noconfirm --clean --distpath dist --workpath build\pyinstaller packaging\yudus-chat.spec || (echo PyInstaller failed & exit /b 1)

echo.
echo Done: "dist\Yudus Chat\yudus-chat.exe" (window), yudus-chat-browser.exe (browser)
endlocal
