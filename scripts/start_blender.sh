#!/usr/bin/env bash
# Start Blender with the MCP bridge and wait until it answers.
# Usage: scripts/start_blender.sh [--headless] [file.blend]
#   default: opens the Blender UI (the add-on auto-starts the server).
#   --headless: no UI, runs scripts/serve_background.py (stop it with Ctrl+C or kill).
# Env: BLENDER (path to the binary), BLENDER_MCP_PORT (default 9100), BLENDER_MCP_WAIT (seconds, default 60).
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${BLENDER_MCP_PORT:-9100}"
WAIT="${BLENDER_MCP_WAIT:-60}"
BLENDER="${BLENDER:-$(command -v blender || echo /Applications/Blender.app/Contents/MacOS/Blender)}"
HEADLESS=0
if [ "${1:-}" = "--headless" ]; then HEADLESS=1; shift; fi
FILE="${1:-}"

if "$REPO/scripts/check.sh" "$PORT" >/dev/null 2>&1; then
  echo "Blender MCP already running on port $PORT."
  exit 0
fi
[ -x "$BLENDER" ] || { echo "Blender not found at $BLENDER (set BLENDER=/path/to/Blender)." >&2; exit 1; }

LOG="${TMPDIR:-/tmp}/blender-mcp.log"
if [ $HEADLESS -eq 1 ]; then
  nohup "$BLENDER" --background ${FILE:+"$FILE"} --python "$REPO/scripts/serve_background.py" -- --port "$PORT" >"$LOG" 2>&1 &
else
  nohup "$BLENDER" ${FILE:+"$FILE"} >"$LOG" 2>&1 &
fi
echo "Started Blender (pid $!, log $LOG). Waiting up to ${WAIT}s for port $PORT..."

for _ in $(seq 1 "$WAIT"); do
  if "$REPO/scripts/check.sh" "$PORT" >/dev/null 2>&1; then
    echo "Blender MCP is up on http://127.0.0.1:$PORT/mcp"
    exit 0
  fi
  sleep 1
done
echo "Blender started but the MCP server did not answer within ${WAIT}s. Is the add-on enabled? Run ./install.sh, then retry. Log: $LOG" >&2
exit 1
