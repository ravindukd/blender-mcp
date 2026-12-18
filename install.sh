#!/usr/bin/env bash
# Symlink the add-on into Blender's user add-ons folder and enable it.
# Usage: ./install.sh [path/to/blender]
set -euo pipefail

BLENDER="${1:-$(command -v blender || echo /Applications/Blender.app/Contents/MacOS/Blender)}"
REPO="$(cd "$(dirname "$0")" && pwd)"

ADDONS_DIR="$("$BLENDER" --background --factory-startup --python-expr \
  "import bpy; print('ADDONS=' + bpy.utils.user_resource('SCRIPTS', path='addons', create=True))" 2>/dev/null \
  | sed -n 's/^ADDONS=//p')"
[ -n "$ADDONS_DIR" ] || { echo "Could not locate Blender's add-ons folder." >&2; exit 1; }

mkdir -p "$ADDONS_DIR"
ln -sfn "$REPO/blender_mcp" "$ADDONS_DIR/blender_mcp"
echo "Linked $ADDONS_DIR/blender_mcp -> $REPO/blender_mcp"

"$BLENDER" --background --python-expr "
import bpy, addon_utils
addon_utils.enable('blender_mcp', default_set=True, persistent=True)
bpy.ops.wm.save_userpref()
print('ENABLED=' + str(addon_utils.check('blender_mcp')))
" 2>/dev/null | grep '^ENABLED=' || true

echo "Done. Open Blender; the server auto-starts at http://127.0.0.1:9100/mcp (Sidebar > MCP tab)."
