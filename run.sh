#!/usr/bin/env sh
# Score Ticker launcher for macOS and Linux.
cd "$(dirname "$0")" || exit 1
exec python3 score_ticker.py "$@"
