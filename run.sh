#!/usr/bin/env bash
# Run Yudus Chat from the current source code, without packaging it.
#
#   ./run.sh             the desktop window (on Linux: a browser tab)
#   ./run.sh --open      a browser tab (any yudus-chat option works, see --help)
#
# Needs uv and Node.js 22+. Uses the same chats and settings as the built app.

set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

# Started from a file manager, the terminal would close before the error can be read.
on_exit() {
  local status=$?
  if [ "$status" -ne 0 ] && [ "$status" -ne 130 ] && [ -t 0 ]; then
    read -rp "Failed. Press Enter to close. " || true
  fi
  exit "$status"
}
trap on_exit EXIT

command -v uv >/dev/null || { echo "uv not found: https://docs.astral.sh/uv/" >&2; exit 1; }
command -v npm >/dev/null || { echo "npm not found: install Node.js 22 or newer" >&2; exit 1; }

# Install packages the first time, and again when package-lock.json changes.
(
  cd frontend
  if ! cmp -s package-lock.json node_modules/.installed-lock.json; then
    echo "Installing frontend packages..."
    npm ci --no-audit --no-fund
    cp package-lock.json node_modules/.installed-lock.json
  fi
  echo "Updating the frontend..."
  npm exec -- vite build --logLevel error
)

if [ $# -eq 0 ]; then
  case "$(uname -s)" in
    Linux) set -- --open ;; # the window needs GTK or Qt bindings, which uv doesn't install
    *) set -- --app ;;
  esac
fi
echo "Starting Yudus Chat. Closing this terminal closes the app."
uv run yudus-chat "$@"
