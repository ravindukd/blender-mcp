"""Run the MCP server in a headless Blender (no UI).

    blender --background [file.blend] --python scripts/serve_background.py -- [--port 9100]

Timers don't run in background mode, so this script drains the job queue in a
loop on the main thread until interrupted (Ctrl+C).
"""

import argparse
import os
import sys
import time

import bpy

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, default=int(os.environ.get("BLENDER_MCP_PORT", 9100)))
opts = parser.parse_args(argv)

try:
    from blender_mcp import server
except ImportError:
    # Running from the repo without installing: put the repo root on sys.path.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from blender_mcp import server

server.start(opts.port)
print(f"[Blender MCP] Headless mode (Blender {bpy.app.version_string}). Ctrl+C to quit.", flush=True)
try:
    while server.is_running():
        if server.pump() == 0:
            time.sleep(0.01)
except KeyboardInterrupt:
    pass
finally:
    server.stop()
