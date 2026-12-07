#!/usr/bin/env bash
set -u

cd "$(dirname "$0")" || exit 1
printf '\033]0;Binance OHLCV Cacher — Nima Ramezani (@NimawR)\007'

if command -v python3 >/dev/null 2>&1; then
    python3 "main.py" "$@"
    exit_code=$?
elif command -v python >/dev/null 2>&1; then
    python "main.py" "$@"
    exit_code=$?
else
    echo "[ERROR] Python 3 was not found in PATH. Please install Python 3 and try again."
    read -r -p "Press Enter to close..."
    exit 1
fi

if [ "$exit_code" -ne 0 ]; then
    echo ""
    read -r -p "Exited with code $exit_code. Press Enter to close..."
fi
exit "$exit_code"
