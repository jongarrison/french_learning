#!/usr/bin/env bash

# Static web server for Les Trois Mousquetaires
# Serves content from the public/ directory

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PUBLIC_DIR="$SCRIPT_DIR/public"
PORT="${PORT:-8000}"

# Create public directory if it doesn't exist
if [ ! -d "$PUBLIC_DIR" ]; then
    echo "Creating public directory..."
    mkdir -p "$PUBLIC_DIR"
fi

# Check if public directory is empty and offer to copy the HTML file
if [ -z "$(ls -A "$PUBLIC_DIR")" ]; then
    if [ -f "$SCRIPT_DIR/les_trois_mousquetaires.html" ]; then
        echo "Public directory is empty. Copying les_trois_mousquetaires.html to public/index.html..."
        cp "$SCRIPT_DIR/les_trois_mousquetaires.html" "$PUBLIC_DIR/index.html"
    fi
fi

echo "========================================"
echo "Starting static web server..."
echo "Serving from: $PUBLIC_DIR"
echo "URL: http://localhost:$PORT"
echo "========================================"
echo ""
echo "Press Ctrl+C to stop the server"
echo ""

cd "$PUBLIC_DIR"

# Try Python 3 first, then Python 2 as fallback
if command -v python3 &> /dev/null; then
    python3 -m http.server "$PORT"
elif command -v python &> /dev/null; then
    python -m http.server "$PORT"
else
    echo "Error: Python is not installed"
    exit 1
fi
