---
name: blender-game-assets
description: Model, texture, bake, validate and export game-ready 3D assets in Blender through the Blender MCP server (execute_python, render_preview, bake_maps, validate_asset, export_glb). Use when asked to model, build, sculpt, block out or improve a 3D asset, prop, vehicle, building or environment piece for a game engine (Godot, Unity, Unreal), or to turn primitives into real models.
---

# Game assets with Blender MCP

The server runs inside Blender at `http://127.0.0.1:9100/mcp`. If tools fail to connect, ask the user to open Blender
(the add-on auto-starts) or run `blender --background --python scripts/serve_background.py` from the blender-mcp repo.

## The loop (never skip the look step)

1. **Brief** – write down: real-world size in metres, the gameplay constraints (walkable floors, door widths,
   attachment points, collision), the triangle budget, and 2-3 reference adjectives (e.g. "armoured, predatory, worn").
2. **Block out** with `execute_python`: big forms only, correct dimensions. `render_preview` with `style="clay"`,
   `views=["iso","front","left","top"]` (one labelled 2x2 sheet; add `sheet=false` only when one view needs full size). Fix proportions and silhouette before adding any detail.
3. **Secondary forms**: panel splits, overhangs, bevels, insets, repeated elements. Clay render again.
4. **Materials**: Principled BSDF, physically plausible values (below). `render_preview style="material"`.
   For surface detail, bake it from a high-poly version (see Bake workflow).
5. **Validate** with `validate_asset` (pass `max_tris`). Fix every ERROR; justify any WARN you leave.
6. **Export** with `export_glb` straight into the game project's assets folder.

After each render, critique the image explicitly against the brief (silhouette, proportions, detail density,
readability at game distance) and state what you will change. Iterate at least twice on form before materials.

## What makes it read as "real" rather than "primitive"

- **Bevel every hard edge.** Real objects have no razor edges; bevels catch highlights. Use a Bevel modifier
  (`limit_method='ANGLE'`, width 1-3% of the part size, 2-3 segments) plus `shade_smooth_by_angle` / weighted normals.
- **Silhouette first.** Taper, chamfer and break up long straight runs. Nothing important should be a plain box.
- **Detail hierarchy**: large forms (70%), medium (20%), small (10%). Cluster detail; leave rest areas calm.
- **Repetition with variation**: arrays and instanced parts (bolts, plates, scales) with small offsets/rotations.
- **Thickness**: panels and shells need believable thickness (a 1 cm sheet looks like paper at game scale).
- **Wear**: edges and cavities differ from flat faces (roughness/colour variation), not uniform colour.

## Bake workflow (detail without triangles)

1. **High-poly** (`*_high`): put the surface detail here, using Geometry Nodes, Subdivision, Displace or booleans.
   Scales, rivets, dents, seams and panel lines belong in the **normal map, not the game mesh**.
2. **Low-poly** (the game mesh): silhouette only, within budget, UV-unwrapped with no overlaps and a little island padding.
   It must cover the high-poly closely. Raise `cage_extrusion` until rays clear the high-poly bulges.
3. `bake_maps(target="X", source="X_high", maps=["normal","ao","curvature","mask"], output_dir=<game>/textures)`.
   Read the stats: a `WARN near-uniform` map is blank, usually because of bad UVs, a cage that is too small, or a source that does not overlap.
   Then `render_preview style="lookdev"` with the maps applied.
4. **Materials** use the maps. In Blender, feed the normal map (Non-Color) into a Normal Map node. In Godot, use `normal_texture`
   and the `ao`/mask channels (mask: R=AO, G=curvature for edge wear, B=dirt for cavities).
   Normals are tangent-space **OpenGL** (+Y), which is what Godot expects, so don't flip green. Unreal needs green flipped.

Skip the bake for tiny props and use plain material values. Bake when detail would otherwise cost thousands of triangles.

## Material reference (Principled BSDF)

| Surface | Base colour (linear) | Metallic | Roughness |
|---|---|---|---|
| Painted metal | any, not pure black/white | 0 | 0.35-0.6 |
| Bare steel / iron | 0.55-0.6 grey | 1 | 0.25-0.5 |
| Brass / bronze | (0.7, 0.5, 0.25)-ish | 1 | 0.3-0.45 |
| Rubber / polymer | 0.02-0.1 | 0 | 0.6-0.9 |
| Stone / sand | 0.2-0.6 | 0 | 0.7-0.95 |
| Glass | – | 0 | 0-0.05, transmission 1 |

Keep albedo between ~0.03 and ~0.85. Emission is for actual light sources only, small areas.

## Engine-ready rules

- Metres, Z-up in Blender (glTF exports Y-up). Apply scale (`bpy.ops.object.transform_apply(scale=True)`)
  before export; never negative scale.
- Origin where the engine expects the pivot (usually base centre, or the attachment point).
- One object per independently moving part; parent them and export the root.
- UV-unwrap anything that will get textures (`bpy.ops.uv.smart_project` is fine for hard-surface).
- Collision is separate: keep simple boxes/convex hulls. For Godot, name a mesh `Name-colonly` (box/convex) or
  `Name-col` to have the importer generate physics bodies.
- Budgets (guide): hero vehicle segment 5-15k tris, large prop 1-5k, small prop < 1k.

## Practical bpy notes (Blender 4.2+/5.x)

- Prefer the data/bmesh API over `bpy.ops` in `execute_python`; ops depend on context and selection.
- Build helpers once (`def panel(...)`) — globals persist between `execute_python` calls.
- Modifier stack order for hard-surface: Mirror -> Boolean(s) -> Bevel -> Weighted Normal.
- Put each asset in its own collection; export with `export_glb(collection=...)`.
