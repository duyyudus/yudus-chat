@echo off
rem Build Yudus Chat for Windows into dist\Yudus Chat (no installer: run it from there).
rem
rem   build.bat              waits for a key at the end, so a double-clicked window stays open
rem   build.bat --no-pause   ends at once (for scripts); the exit code is 0 only on success
rem
rem   dist\Yudus Chat\yudus-chat.exe           the standalone desktop app (its own window)
rem   dist\Yudus Chat\yudus-chat-browser.exe   serves the app for a browser tab (--help for options)
rem
rem Needs uv and Node.js 22+. Copy or move the whole "Yudus Chat" folder anywhere you like;
rem chats and settings are kept apart, in %LOCALAPPDATA%\yudus-chat.

setlocal EnableExtensions
cd /d "%~dp0"

call :build
set "RESULT=%errorlevel%"

echo.
if "%RESULT%"=="0" (
    echo === BUILD SUCCEEDED
    echo "dist\Yudus Chat\yudus-chat.exe" ^(window^), yudus-chat-browser.exe ^(browser^)
) else (
    echo === BUILD FAILED: see the messages above
)
if /i not "%~1"=="--no-pause" pause
exit /b %RESULT%


:build
where uv >nul 2>nul || (echo uv not found: https://docs.astral.sh/uv/ & exit /b 1)
where npm >nul 2>nul || (echo npm not found: install Node.js 22 or newer & exit /b 1)

rem Windows locks the files of running programs, and the build replaces them: dev mode's Vite
rem holds frontend\node_modules, the built app holds dist. Stop before npm ci deletes anything.
set "ROOT=%~dp0"
powershell -NoProfile -Command "$r = $env:ROOT; $p = Get-CimInstance Win32_Process; if ($p | Where-Object { $_.Name -eq 'node.exe' -and $_.CommandLine -like ('*' + $r + 'frontend\node_modules\*') }) { exit 10 }; if ($p | Where-Object { $_.ExecutablePath -like ($r + 'dist\*') }) { exit 11 }; exit 0"
if "%errorlevel%"=="10" (echo Dev mode is running: close it and its run-dev window, then build again. & exit /b 1)
if "%errorlevel%"=="11" (echo Yudus Chat is running from dist: close it, then build again. & exit /b 1)

echo.
echo === [1/2] Frontend
pushd frontend
rem Reinstall packages only when package-lock.json has changed (run.bat and run-dev.bat do the same).
fc /b package-lock.json node_modules\.installed-lock.json >nul 2>nul && goto :packages_ready
echo Installing frontend packages...
call npm ci --no-audit --no-fund || (popd & echo npm ci failed & exit /b 1)
copy /y package-lock.json node_modules\.installed-lock.json >nul

:packages_ready
call npm run build || (popd & echo Frontend build failed & exit /b 1)
popd

echo.
echo === [2/2] App (PyInstaller)
uv sync --group build || (echo uv sync failed & exit /b 1)
uv run --group build pyinstaller --noconfirm --clean --distpath dist --workpath build\pyinstaller packaging\yudus-chat.spec || (echo PyInstaller failed & exit /b 1)
exit /b 0
