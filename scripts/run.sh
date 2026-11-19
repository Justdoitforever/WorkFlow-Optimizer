#!/usr/bin/env bash
# Start the Equity Research Workbench on macOS / Linux, then open http://127.0.0.1:8050 (or ERW_PORT).
# Run ./scripts/setup.sh first.
set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
command -v uv >/dev/null 2>&1 || export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
  echo "uv not found. Run ./scripts/setup.sh first."; exit 1
fi
export PYTHONUTF8=1
echo "Starting the app. Open http://127.0.0.1:8050 in your browser. Press Ctrl+C to stop."
exec uv run python -m app
