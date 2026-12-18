#!/usr/bin/env bash
# Health check for the Blender MCP bridge. Exit 0 when the server answers, 1 when it does not.
# Usage: scripts/check.sh [port]   (default 9100, or $BLENDER_MCP_PORT)
set -u
PORT="${1:-${BLENDER_MCP_PORT:-9100}}"
URL="http://127.0.0.1:${PORT}/mcp"

REPLY="$(curl -sS --max-time 5 -X POST "$URL" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"check","version":"1"}}}' 2>&1)"
STATUS=$?

if [ $STATUS -ne 0 ]; then
  echo "Blender MCP is DOWN: nothing answers on ${URL} (${REPLY##*curl: })." >&2
  echo "Start it with: scripts/start_blender.sh" >&2
  exit 1
fi
case "$REPLY" in
  *'"result"'*) echo "Blender MCP is UP on ${URL}"; exit 0 ;;
  *) echo "Blender MCP answered on ${URL} but not as an MCP server: ${REPLY:0:200}" >&2; exit 1 ;;
esac
