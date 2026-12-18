# Blender MCP

An embedded Model Context Protocol (MCP) server for Blender 4.2+ (tested on 5.3).

It runs inside Blender as an add-on, with no external dependencies: pure Python stdlib, and no Node, `uvx` or socket bridge. It exposes a Streamable HTTP MCP endpoint at `http://127.0.0.1:9100/mcp`. Its sibling project, [godot-mcp](https://github.com/ravindukd/godot-mcp), uses the same design.

## Tools

| Tool | What it does |
|---|---|
| `execute_python` | Runs Python with `bpy`, `bmesh`, `mathutils`, `math` and `Vector` available. Returns `print` output and `result`. Globals persist between calls. |
| `get_scene_info` | Lists objects with their transform, dimensions, triangle counts (after modifiers), materials and modifiers. |
| `get_object_info` | Detail for one object: world bounding box, UVs, n-gons, Principled BSDF values, children. |
| `render_preview` | Auto-framed renders from `iso`, `front`, `left`, `top` and other angles, returned as images. `clay` (Workbench) shows form; `material` (EEVEE) shows surfaces; `lookdev` (Cycles, AgX, procedural sky, denoised) is the slow final check. Several views come back as one labelled grid (at most 1536 px, about half the image tokens of separate images); `sheet: false` returns one image per view. Temporary cameras and lights are cleaned up afterwards. |
| `bake_maps` | Cycles bakes onto a UV-unwrapped low-poly target, from a high-poly source (selected-to-active) or from itself: `normal` (tangent space, OpenGL as Godot expects), `ao`, `curvature`, `roughness`, `base_color`, and `mask` (R=AO, G=curvature, B=dirt). Writes `<target>_<map>.png` and returns per-channel stats, with a WARN for blank maps. Works headless. |
| `validate_asset` | Game-readiness checks: negative or unapplied scale, non-manifold edges, inconsistent normals, loose geometry, doubles, UVs, materials, triangle budget. |
| `export_glb` | Exports a glTF binary (Y-up, modifiers applied) of objects or a collection, including children. |
| `import_model` | Imports glb, gltf, fbx, obj, stl or ply files, for example AI-generated or downloaded models. |

## Install

```bash
brew install --cask blender   # if needed
./install.sh                  # symlinks blender_mcp/ into Blender's add-ons and enables it
```

Open Blender. The server auto-starts; check **3D Viewport → Sidebar (N) → MCP**. The port and auto-start can be changed under **Preferences → Add-ons → Blender MCP Server**.

### Headless (no UI)

```bash
blender --background [scene.blend] --python scripts/serve_background.py -- --port 9100
```

## Start and check

If a client reports `ECONNREFUSED`, Blender is not running or the add-on is off.

```bash
scripts/check.sh                    # exit 0 if the server answers, 1 with a clear message if not
scripts/start_blender.sh            # open Blender (UI) and wait until port 9100 answers
scripts/start_blender.sh --headless # no UI; log in $TMPDIR/blender-mcp.log
```

Env: `BLENDER` (binary path), `BLENDER_MCP_PORT` (default 9100), `BLENDER_MCP_WAIT` (seconds, default 60).

## Connect a client

Any MCP client that supports Streamable HTTP can connect. Point it at the URL, for example in its MCP config file:

```json
{ "mcpServers": { "blender": { "url": "http://127.0.0.1:9100/mcp" } } }
```

Clients with a CLI usually offer an "add server" command that takes the same URL (`http://127.0.0.1:9100/mcp`, transport `http`).

## Skill

`skills/blender-game-assets/SKILL.md` teaches agents the block-out → render → critique → validate → export loop and the rules that make models read as real. Copy or symlink the `skills/blender-game-assets` folder into your agent's skills directory if it supports `SKILL.md` skills; otherwise paste the file into its instructions.

## How it works

`bpy` is only safe on Blender's main thread, so requests are handled like this:

1. A `ThreadingHTTPServer` on a background thread receives each request.
2. It puts the request on a queue.
3. A main-thread pump runs the queued jobs: a `bpy.app.timers` callback in the UI, or a loop in headless mode.
4. The HTTP thread waits for the result and sends it back. Renders time out after 10 minutes.

## Security

`execute_python` runs arbitrary code, so the transport:

- binds to `127.0.0.1` only
- rejects any browser `Origin` that isn't localhost (DNS-rebinding protection, as the MCP spec requires)
- requires `Content-Type: application/json`, which forces a CORS preflight and stops web pages from sending "simple" cross-site POSTs
- sends no CORS headers, so browsers never approve cross-origin calls

## Test

```bash
blender --background --factory-startup --python scripts/serve_background.py -- --port 9101 &
python3 tests/smoke_test.py --port 9101
```

## License

MIT, see [LICENSE](LICENSE).
