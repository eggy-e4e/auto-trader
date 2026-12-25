#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"
export PYTHONPATH="$DIR/src"
exec caffeinate -i "$DIR/.venv/bin/python" -m autotrader pm-live-loop --interval "${1:-60}" --confirm LIVE
