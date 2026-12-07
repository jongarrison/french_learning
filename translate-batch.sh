#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: Python 3 is required." >&2
    exit 1
fi

if [[ "$(uname -s)" == "Darwin" ]]; then
    if ! command -v caffeinate >/dev/null 2>&1; then
        echo "Error: macOS caffeinate is required to prevent sleep during translation." >&2
        exit 1
    fi
    exec caffeinate -i python3 scripts/translate_batch.py "$@"
fi

exec python3 scripts/translate_batch.py "$@"
