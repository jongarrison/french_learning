#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

if ! command -v node >/dev/null 2>&1; then
    echo "Error: Node.js 20 or newer is required." >&2
    exit 1
fi

exec node scripts/serve.mjs
