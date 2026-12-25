#!/usr/bin/env bash
# Double-clickable macOS setup for AutoTrader.
set -u
cd "$(dirname "$0")" || exit 1
ROOT="$(pwd)"

pause_on_exit() {
    echo ""
    read -r -p "Press Return to close this window..." _ || true
}

trap 'echo ""; echo "Setup stopped due to an error."; pause_on_exit' ERR

if [ "$(uname -s)" != "Darwin" ]; then
    echo "AutoTrader's native widget is macOS-exclusive."
    exit 1
fi

if ! xcrun --find swiftc >/dev/null 2>&1; then
    echo "Xcode Command Line Tools are required to compile the SwiftUI widget."
    echo "Running: xcode-select --install"
    xcode-select --install || true
    echo "Complete the Apple installer dialog, then double-click Setup.command again."
    pause_on_exit
    exit 0
fi

PY=""
for cand in python3.12 python3.13 python3; do
    if command -v "$cand" >/dev/null 2>&1; then
        if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
            PY="$(command -v "$cand")"
            break
        fi
    fi
done

if [ -z "$PY" ]; then
    echo "Python 3.11+ not found. Install it with: brew install python@3.12"
    pause_on_exit
    exit 1
fi

echo "Using Python: $PY"
if [ ! -x ".venv/bin/python" ]; then
    echo "Creating virtual environment in .venv …"
    "$PY" -m venv .venv
fi

echo "Installing Python dependencies …"
.venv/bin/python -m pip --version >/dev/null 2>&1 || .venv/bin/python -m ensurepip --upgrade
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e .

if [ ! -f "config.json" ]; then
    cp config.example.json config.json
    echo "Created local config.json from config.example.json"
fi
mkdir -p data
chmod 700 data

echo "Running offline unit tests …"
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -q

echo "Building native macOS widget …"
./scripts/build_widget.sh

echo ""
echo "Setup complete. Starting AutoTrader Widget …"
echo "- Click the gear icon in the widget header to add API/session keys to macOS Keychain."
echo "- Polymarket paper mode and Hyperliquid testnet/paper views work out of the box."
open "$ROOT/native-widget/AutoTraderWidget.app"

trap - ERR
pause_on_exit
