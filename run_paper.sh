#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONPATH="$DIR/src"
exec caffeinate -i "$DIR/.venv/bin/python" -m autotrader paper-loop --interval "${1:-30}"
