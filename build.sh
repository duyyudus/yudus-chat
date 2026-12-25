#!/usr/bin/env bash
# Build Yudus Chat for macOS or Linux into "dist/Yudus Chat" (no installer: run it from there).
# The build is for the system it runs on; on Windows, use build.bat.
#
#   ./build.sh               waits for Enter at the end, so the result can be read
#   ./build.sh --no-pause    ends at once (for scripts); the exit code is 0 only on success
#
#   dist/Yudus Chat/yudus-chat            macOS: the desktop app (its own window)
#   dist/Yudus Chat/yudus-chat-browser    serves the app for a browser tab (--help for options)
#
# Needs uv and Node.js 22+. Copy or move the whole "Yudus Chat" folder anywhere you like;
# chats and settings are kept apart, in the user's data folder.

set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

pause=1
if [ "${1:-}" = --no-pause ]; then pause=0; fi

on_exit() {
  local status=$?
  echo
  if [ "$status" -eq 0 ]; then
    echo "=== BUILD SUCCEEDED"
    if [ "$(uname -s)" = Darwin ]; then
      echo '"dist/Yudus Chat/yudus-chat" (window), yudus-chat-browser (browser)'
    else # the window needs GTK or Qt bindings, which the build doesn't include
      echo 'Run it in a browser tab: "dist/Yudus Chat/yudus-chat-browser" --open'
    fi
  else
    echo "=== BUILD FAILED: see the messages above"
  fi
  if [ "$pause" -eq 1 ] && [ "$status" -ne 130 ] && [ -t 0 ]; then
    read -rp "Press Enter to close. " || true
  fi
  exit "$status"
}
trap on_exit EXIT

case "$(uname -s)" in
  Darwin | Linux) ;;
  *) echo "build.sh is for macOS and Linux: on Windows, use build.bat" >&2; exit 1 ;;
esac
command -v uv >/dev/null || { echo "uv not found: https://docs.astral.sh/uv/" >&2; exit 1; }
command -v npm >/dev/null || { echo "npm not found: install Node.js 22 or newer" >&2; exit 1; }

echo
echo "=== [1/2] Frontend"
(
  cd frontend
  # Reinstall packages only when package-lock.json has changed (run.sh and run-dev.sh do the same).
  if ! cmp -s package-lock.json node_modules/.installed-lock.json; then
    echo "Installing frontend packages..."
    npm ci --no-audit --no-fund
    cp package-lock.json node_modules/.installed-lock.json
  fi
  npm run build
)

echo
echo "=== [2/2] App (PyInstaller)"
uv sync --group build
uv run --group build pyinstaller --noconfirm --clean --distpath dist \
  --workpath build/pyinstaller packaging/yudus-chat.spec
