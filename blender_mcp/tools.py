"""MCP tool definitions and implementations. Every function runs on Blender's main thread."""

from __future__ import annotations

import base64
import contextlib
import io
import math
import os
import tempfile
import time
import traceback

import bmesh
import bpy
import mathutils
from mathutils import Vector


class ToolError(Exception):
    """Expected, user-facing failure (bad argument, missing object...)."""


def text(msg: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": msg}], "isError": is_error}


def error(msg: str) -> dict:
    return text(msg, is_error=True)


# --------------------------------------------------------------------------- #
# Tool schema
# --------------------------------------------------------------------------- #

_OBJECTS_PROP = {
    "type": "array",
    "items": {"type": "string"},
    "description": "Object names. Omit to use all visible mesh objects.",
}

_DEFINITIONS = [
    {
        "name": "execute_python",
        "description": (
            "Run Python inside Blender with bpy, bmesh, mathutils, math and Vector pre-imported. "
            "print() output is returned; assign to `result` to return a value. Globals persist between "
            "calls (helper functions stay defined) unless fresh=true. This is the main modelling tool: "
            "prefer bmesh/data API over bpy.ops where possible, and keep real-world metres."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Python source to execute."},
                "fresh": {"type": "boolean", "description": "Start from an empty namespace. Default false."},
            },
            "required": ["code"],
        },
    },
    {
        "name": "get_scene_info",
        "description": "List scene objects with transform, dimensions, triangle counts, materials and modifiers, plus totals.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_objects": {"type": "integer", "description": "Cap on listed objects. Default 200."},
            },
        },
    },
    {
        "name": "get_object_info",
        "description": "Detailed info for one object: world bounding box, mesh stats, UV layers, material parameters, modifiers, custom properties.",
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "render_preview",
        "description": (
            "Render the given objects from one or more auto-framed angles and return the images so you can see "
            "the result. style='clay' (fast Workbench, grey, cavity shading) judges form and silhouette; "
            "style='material' (EEVEE) judges materials and lighting; style='lookdev' (Cycles, AgX, procedural sky "
            "gradient, denoised) is the slow, most faithful check of baked maps and final materials. "
            "Other objects are hidden unless isolate=false."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "objects": _OBJECTS_PROP,
                "views": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["front", "back", "left", "right", "top", "bottom", "iso", "iso_back", "three_quarter", "camera"],
                    },
                    "description": "Angles to render. Default ['iso']. 'camera' uses the scene camera.",
                },
                "style": {"type": "string", "enum": ["clay", "material", "lookdev"], "description": "Default 'material'."},
                "resolution": {"type": "integer", "description": "Square image size per view in pixels (128-2048). Default 768. With a sheet, views shrink so the sheet stays <= 1536 px."},
                "sheet": {"type": "boolean", "description": "Several views come back as one labelled grid image (about half the image tokens of separate images). Default true; false returns one image per view."},
                "isolate": {"type": "boolean", "description": "Hide non-target objects while rendering. Default true."},
                "studio_lighting": {"type": "boolean", "description": "Add temporary key/fill/rim lights and a neutral world. Default true."},
                "samples": {"type": "integer", "description": "EEVEE (material) or Cycles (lookdev) render samples. Default 32."},
            },
        },
    },
    {
        "name": "bake_maps",
        "description": (
            "Bake texture maps with Cycles onto a UV-unwrapped low-poly `target`, optionally from a high-poly `source` "
            "(selected-to-active). Maps: normal (tangent space, OpenGL / Godot convention), ao, curvature (pointiness), "
            "roughness, base_color, mask (packed R=AO, G=curvature, B=dirt). Writes <target>_<map>.png into output_dir "
            "and returns per-channel stats; WARN flags near-uniform (likely blank) maps. Works headless."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Low-poly mesh object that receives the maps (needs a UV map)."},
                "source": {"type": "string", "description": "High-poly mesh to bake from. Omit to bake the target from itself."},
                "maps": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["normal", "ao", "curvature", "roughness", "base_color", "mask"]},
                    "description": "Default ['normal','ao'].",
                },
                "output_dir": {"type": "string", "description": "Absolute folder for the PNGs. Created if missing."},
                "uv_map": {"type": "string", "description": "UV map to bake into. Default: the active one."},
                "resolution": {"type": "integer", "description": "Square map size in pixels (16-8192). Default 1024."},
                "margin": {"type": "integer", "description": "Edge padding in pixels. Default 8."},
                "samples": {"type": "integer", "description": "Cycles samples. Default 32."},
                "cage_extrusion": {"type": "number", "description": "Ray start offset outward from the target (with source). Default 0.05."},
                "max_ray_distance": {"type": "number", "description": "Max ray distance (with source), 0 = unlimited. Default 0."},
            },
            "required": ["target", "output_dir"],
        },
    },
    {
        "name": "validate_asset",
        "description": (
            "Game-readiness checks per mesh: unapplied/negative scale, non-manifold and boundary edges, inconsistent "
            "normals, loose geometry, zero-area faces, duplicate vertices, n-gons, missing UVs/materials, triangle budget."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "objects": _OBJECTS_PROP,
                "max_tris": {"type": "integer", "description": "Triangle budget per object (after modifiers)."},
            },
        },
    },
    {
        "name": "export_glb",
        "description": (
            "Export objects (or a collection) to a binary glTF (.glb), Y-up, modifiers applied. Godot import hints: "
            "suffix an object name with -col / -colonly / -convcolonly to generate collision on import."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "filepath": {"type": "string", "description": "Absolute output path ending in .glb. Parent folders are created."},
                "objects": _OBJECTS_PROP,
                "collection": {"type": "string", "description": "Export every object in this collection instead of `objects`."},
                "apply_modifiers": {"type": "boolean", "description": "Default true."},
                "extra_options": {"type": "object", "description": "Extra keyword arguments passed to bpy.ops.export_scene.gltf."},
            },
            "required": ["filepath"],
        },
    },
    {
        "name": "import_model",
        "description": "Import a .glb/.gltf/.fbx/.obj/.stl/.ply file (e.g. an AI-generated or downloaded model). Returns the new object names.",
        "inputSchema": {
            "type": "object",
            "properties": {"filepath": {"type": "string", "description": "Absolute path to the model file."}},
            "required": ["filepath"],
        },
    },
]


def definitions() -> list:
    return _DEFINITIONS


def call(name: str, args: dict) -> dict:
    fn = _DISPATCH.get(name)
    if fn is None:
        raise ToolError(f"Unknown tool: {name}")
    # Earlier execute_python calls may have left matrix_world / view-layer
    # membership stale (no redraw happens in between, especially headless).
    bpy.context.view_layer.update()
    return fn(args)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _scene():
    return bpy.context.scene


def _fmt_vec(v, nd=3):
    return [round(float(x), nd) for x in v]


def _resolve_objects(names: list | None, meshes_only: bool = True) -> list:
    if names:
        missing = [n for n in names if n not in bpy.data.objects]
        if missing:
            raise ToolError(f"Objects not found: {missing}")
        return [bpy.data.objects[n] for n in names]
    objs = [o for o in _scene().objects if o.visible_get()]
    if meshes_only:
        objs = [o for o in objs if o.type == "MESH"]
    if not objs:
        raise ToolError("No visible mesh objects in the scene.")
    return objs


def _tri_count(obj) -> int:
    """Triangles after modifiers (what actually gets exported/rendered)."""
    if obj.type != "MESH":
        return 0
    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_obj = obj.evaluated_get(depsgraph)
    mesh = eval_obj.to_mesh()
    try:
        return sum(len(p.vertices) - 2 for p in mesh.polygons)
    finally:
        eval_obj.to_mesh_clear()


def _world_bbox(objs) -> tuple[Vector, Vector]:
    depsgraph = bpy.context.evaluated_depsgraph_get()
    lo = Vector((math.inf,) * 3)
    hi = Vector((-math.inf,) * 3)
    for obj in objs:
        ev = obj.evaluated_get(depsgraph)
        for corner in ev.bound_box:
            p = ev.matrix_world @ Vector(corner)
            lo = Vector(map(min, lo, p))
            hi = Vector(map(max, hi, p))
    if lo.x == math.inf:
        raise ToolError("Could not compute a bounding box for the target objects.")
    return lo, hi


def _object_summary(obj) -> dict:
    data = {
        "name": obj.name,
        "type": obj.type,
        "parent": obj.parent.name if obj.parent else None,
        "collections": [c.name for c in obj.users_collection],
        "location": _fmt_vec(obj.location),
        "rotation_deg": _fmt_vec([math.degrees(a) for a in obj.rotation_euler], 2),
        "scale": _fmt_vec(obj.scale),
        "dimensions": _fmt_vec(obj.dimensions),
        "visible": obj.visible_get(),
    }
    if obj.type == "MESH":
        me = obj.data
        data.update({
            "verts": len(me.vertices),
            "faces": len(me.polygons),
            "tris_evaluated": _tri_count(obj),
            "materials": [s.material.name if s.material else None for s in obj.material_slots],
            "modifiers": [f"{m.name} ({m.type})" for m in obj.modifiers],
        })
    return data


def _engine_id(style: str) -> str:
    items = {e.identifier for e in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items}
    if style == "clay":
        return "BLENDER_WORKBENCH"  # always built in, even if not listed before first use
    if style == "lookdev":
        return "CYCLES"
    for candidate in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):
        if candidate in items:
            return candidate
    return "BLENDER_WORKBENCH"


_VIEW_DIRS = {
    "front": Vector((0, -1, 0)),
    "back": Vector((0, 1, 0)),
    "left": Vector((-1, 0, 0)),
    "right": Vector((1, 0, 0)),
    "top": Vector((0, 0, 1)),
    "bottom": Vector((0, 0, -1)),
    "iso": Vector((1, -1, 0.8)),
    "iso_back": Vector((-1, 1, 0.8)),
    "three_quarter": Vector((-1, -1.4, 0.45)),
}


def _look_rotation(direction: Vector, up_hint: str = "Y"):
    return direction.to_track_quat("-Z", up_hint).to_euler()


@contextlib.contextmanager
def _saved_attrs(pairs):
    """Restore (obj, attr) pairs after the block, even on error."""
    saved = []
    for owner, attr in pairs:
        try:
            saved.append((owner, attr, getattr(owner, attr)))
        except AttributeError:
            pass
    try:
        yield
    finally:
        for owner, attr, value in reversed(saved):
            try:
                setattr(owner, attr, value)
            except (AttributeError, TypeError, ReferenceError):
                pass


# --------------------------------------------------------------------------- #
# Tools
# --------------------------------------------------------------------------- #

_exec_globals: dict = {}


def _fresh_globals() -> dict:
    return {
        "__name__": "__blender_mcp__",
        "bpy": bpy, "bmesh": bmesh, "mathutils": mathutils, "math": math, "Vector": Vector,
    }


def _execute_python(args: dict) -> dict:
    global _exec_globals
    code = args.get("code") or ""
    if not code.strip():
        raise ToolError("Missing required parameter 'code'.")
    if args.get("fresh") or not _exec_globals:
        _exec_globals = _fresh_globals()
    _exec_globals["result"] = None

    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            exec(compile(code, "<mcp>", "exec"), _exec_globals)
    except Exception:
        return error(out.getvalue() + traceback.format_exc())

    if not bpy.app.background:
        try:
            bpy.ops.ed.undo_push(message="MCP execute_python")
        except RuntimeError:
            pass

    parts = []
    printed = out.getvalue()
    if printed:
        parts.append(printed.rstrip())
    if _exec_globals.get("result") is not None:
        parts.append(f"result: {_exec_globals['result']!r}")
    return text("\n".join(parts) if parts else "OK (no output).")


def _get_scene_info(args: dict) -> dict:
    import json
    scene = _scene()
    limit = int(args.get("max_objects") or 200)
    objs = list(scene.objects)
    listed = [_object_summary(o) for o in objs[:limit]]
    info = {
        "file": bpy.data.filepath or "(unsaved)",
        "scene": scene.name,
        "unit_system": scene.unit_settings.system,
        "unit_scale": scene.unit_settings.scale_length,
        "render_engine": scene.render.engine,
        "object_count": len(objs),
        "total_tris": sum(o.get("tris_evaluated", 0) for o in listed),
        "materials": [m.name for m in bpy.data.materials],
        "collections": [c.name for c in bpy.data.collections],
        "objects": listed,
    }
    if len(objs) > limit:
        info["truncated"] = f"Showing {limit} of {len(objs)} objects."
    return text(json.dumps(info, indent=1))


def _material_summary(mat) -> dict:
    data = {"name": mat.name}
    tree = getattr(mat, "node_tree", None)
    if tree is None:
        return data
    data["nodes"] = sorted({n.type for n in tree.nodes})
    bsdf = next((n for n in tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf:
        def val(name):
            sock = bsdf.inputs.get(name)
            if sock is None:
                return None
            if sock.is_linked:
                return "linked:" + sock.links[0].from_node.type
            v = sock.default_value
            return _fmt_vec(v) if hasattr(v, "__len__") else round(float(v), 3)
        data["principled"] = {k: val(k) for k in ("Base Color", "Metallic", "Roughness", "Normal", "Emission Color", "Emission Strength")}
    return data


def _get_object_info(args: dict) -> dict:
    import json
    name = args.get("name") or ""
    obj = bpy.data.objects.get(name)
    if obj is None:
        raise ToolError(f"Object not found: {name!r}")
    info = _object_summary(obj)
    lo, hi = _world_bbox([obj]) if obj.type in {"MESH", "CURVE", "FONT", "SURFACE", "META"} else (None, None)
    if lo is not None:
        info["world_bbox"] = {"min": _fmt_vec(lo), "max": _fmt_vec(hi), "center": _fmt_vec((lo + hi) / 2)}
    if obj.type == "MESH":
        me = obj.data
        info["uv_layers"] = [uv.name for uv in me.uv_layers]
        info["ngons"] = sum(1 for p in me.polygons if len(p.vertices) > 4)
        info["vertex_groups"] = [g.name for g in obj.vertex_groups]
        info["shape_keys"] = [k.name for k in me.shape_keys.key_blocks] if me.shape_keys else []
        info["material_details"] = [_material_summary(s.material) for s in obj.material_slots if s.material]
    info["children"] = [c.name for c in obj.children]
    info["custom_properties"] = {k: str(obj[k]) for k in obj.keys() if not k.startswith("_")}
    return text(json.dumps(info, indent=1))


def _render_preview(args: dict) -> dict:
    scene = _scene()
    targets = _resolve_objects(args.get("objects"), meshes_only=not args.get("objects"))
    views = args.get("views") or ["iso"]
    style = args.get("style") or "material"
    res = max(128, min(2048, int(args.get("resolution") or 768)))
    sheet = bool(args.get("sheet", True)) and len(views) > 1
    if sheet:
        cols = math.ceil(math.sqrt(len(views)))
        rows = math.ceil(len(views) / cols)
        res = max(128, min(res, (_SHEET_MAX - _SHEET_GAP * (cols - 1)) // cols))
    isolate = args.get("isolate", True)
    studio = args.get("studio_lighting", True)
    samples = max(1, int(args.get("samples") or 32))

    unknown = [v for v in views if v not in _VIEW_DIRS and v != "camera"]
    if unknown:
        raise ToolError(f"Unknown views: {unknown}")
    if "camera" in views and scene.camera is None:
        raise ToolError("View 'camera' requested but the scene has no camera.")

    lo, hi = _world_bbox(targets)
    center = (lo + hi) / 2
    radius = max((hi - lo).length / 2, 0.01)

    render = scene.render
    shading = scene.display.shading
    engine = _engine_id(style)
    target_set = set(targets)

    restore = [
        (scene, "camera"), (scene, "world"),
        (render, "engine"), (render, "resolution_x"), (render, "resolution_y"),
        (render, "resolution_percentage"), (render, "filepath"), (render, "film_transparent"),
        (render.image_settings, "file_format"), (render.image_settings, "color_mode"),
        (shading, "light"), (shading, "color_type"), (shading, "single_color"),
        (shading, "show_cavity"), (shading, "show_shadows"), (shading, "studio_light"),
        (scene.eevee, "taa_render_samples"),
        (scene.view_settings, "view_transform"), (scene.view_settings, "look"),
        (scene.view_settings, "exposure"),
    ]
    cycles = getattr(scene, "cycles", None)
    if engine == "CYCLES":
        if cycles is None:
            raise ToolError("style='lookdev' needs the Cycles add-on, which is not available.")
        restore += [(cycles, "samples"), (cycles, "use_denoising"), (cycles, "denoiser"),
                    (cycles, "use_adaptive_sampling")]
    hidden_for_isolation = []
    temp_objects, temp_data = [], []
    temp_world = None
    tmpdir = tempfile.mkdtemp(prefix="blender_mcp_")
    content = []
    rendered = []  # (view, png path) when building a sheet

    with _saved_attrs(restore):
        try:
            render.engine = engine
            render.resolution_x = res
            render.resolution_y = res
            render.resolution_percentage = 100
            render.film_transparent = False
            render.image_settings.file_format = "PNG"
            render.image_settings.color_mode = "RGB"
            if engine == "BLENDER_WORKBENCH":
                shading.light = "STUDIO"
                shading.color_type = "SINGLE" if style == "clay" else "MATERIAL"
                shading.single_color = (0.8, 0.8, 0.8)
                shading.show_cavity = True
                shading.show_shadows = True
            elif engine == "CYCLES":
                cycles.samples = samples
                cycles.use_adaptive_sampling = True
                try:
                    cycles.use_denoising = True
                    cycles.denoiser = "OPENIMAGEDENOISE"
                except (AttributeError, TypeError):
                    pass
                try:
                    scene.view_settings.view_transform = "AgX"
                    scene.view_settings.look = "None"
                except TypeError:
                    pass
                scene.view_settings.exposure = 0.0
            else:
                scene.eevee.taa_render_samples = samples

            if isolate:
                for o in scene.objects:
                    if o not in target_set and o.type in {"MESH", "CURVE", "FONT", "SURFACE", "META", "VOLUME", "GPENCIL", "GREASEPENCIL"} and not o.hide_render:
                        # keep children of targets (e.g. attached parts) visible
                        if any(p in target_set for p in _ancestors(o)):
                            continue
                        o.hide_render = True
                        hidden_for_isolation.append(o)

            coll = bpy.data.collections.new("_mcp_preview")
            scene.collection.children.link(coll)
            temp_data.append(("collection", coll))

            if studio and engine != "BLENDER_WORKBENCH":
                temp_world = bpy.data.worlds.new("_mcp_world")
                if hasattr(temp_world, "use_nodes"):
                    try:
                        temp_world.use_nodes = True
                    except (AttributeError, TypeError):
                        pass
                bg = temp_world.node_tree.nodes.get("Background") if temp_world.node_tree else None
                if bg and engine == "CYCLES":
                    _sky_gradient(temp_world.node_tree, bg)
                elif bg:
                    bg.inputs["Color"].default_value = (0.32, 0.33, 0.35, 1.0)
                    bg.inputs["Strength"].default_value = 0.6
                else:
                    temp_world.color = (0.32, 0.33, 0.35)
                scene.world = temp_world
                # key, fill, rim
                for lname, energy, rot in (
                    ("_mcp_key", 4.0, (math.radians(50), 0, math.radians(35))),
                    ("_mcp_fill", 1.2, (math.radians(65), 0, math.radians(-120))),
                    ("_mcp_rim", 2.5, (math.radians(110), 0, math.radians(180))),
                ):
                    ld = bpy.data.lights.new(lname, "SUN")
                    ld.energy = energy
                    ld.angle = math.radians(8)
                    lo_obj = bpy.data.objects.new(lname, ld)
                    lo_obj.rotation_euler = rot
                    coll.objects.link(lo_obj)
                    temp_objects.append(lo_obj)
                    temp_data.append(("light", ld))

            cam_data = bpy.data.cameras.new("_mcp_cam")
            cam_data.lens = 50
            cam_data.clip_start = max(0.001, radius * 0.01)
            cam_data.clip_end = radius * 100
            cam_obj = bpy.data.objects.new("_mcp_cam", cam_data)
            coll.objects.link(cam_obj)
            temp_objects.append(cam_obj)
            temp_data.append(("camera", cam_data))
            original_camera = scene.camera
            fov = cam_data.angle  # horizontal == vertical for square renders
            distance = radius / math.sin(fov / 2) * 1.08

            for view in views:
                if view == "camera":
                    scene.camera = original_camera
                else:
                    d = _VIEW_DIRS[view].normalized()
                    cam_obj.location = center + d * distance
                    up = "Z" if view in ("top", "bottom") else "Y"
                    cam_obj.rotation_euler = _look_rotation(-d, up)
                    scene.camera = cam_obj
                path = os.path.join(tmpdir, f"{view}.png")
                render.filepath = path
                bpy.ops.render.render(write_still=True)
                if sheet:
                    rendered.append((view, path))
                    continue
                with open(path, "rb") as fh:
                    data = base64.b64encode(fh.read()).decode("ascii")
                content.append({"type": "text", "text": f"view: {view} ({style}, {engine}, {res}px)"})
                content.append({"type": "image", "data": data, "mimeType": "image/png"})
            if sheet:
                sheet_path = os.path.join(tmpdir, "sheet.png")
                labelled = _contact_sheet(rendered, cols, rows, res, sheet_path)
                with open(sheet_path, "rb") as fh:
                    data = base64.b64encode(fh.read()).decode("ascii")
                order = " | ".join(", ".join(v for v, _ in rendered[r * cols:(r + 1) * cols]) for r in range(rows))
                content.append({"type": "text", "text": (
                    f"views as a {cols}x{rows} sheet, rows top to bottom: {order} "
                    f"({style}, {engine}, {res}px per view{'' if labelled else ', unlabelled'})"
                )})
                content.append({"type": "image", "data": data, "mimeType": "image/png"})
        finally:
            for o in hidden_for_isolation:
                o.hide_render = False
            for o in temp_objects:
                bpy.data.objects.remove(o, do_unlink=True)
            for kind, block in temp_data:
                try:
                    {"collection": bpy.data.collections, "light": bpy.data.lights, "camera": bpy.data.cameras}[kind].remove(block)
                except (ReferenceError, RuntimeError):
                    pass
            # scene.world is restored by _saved_attrs after this block.
            if temp_world is not None:
                bpy.data.worlds.remove(temp_world)
            for f in os.listdir(tmpdir):
                os.remove(os.path.join(tmpdir, f))
            os.rmdir(tmpdir)

    dims = hi - lo
    content.insert(0, {"type": "text", "text": (
        f"Targets: {[o.name for o in targets]} | bbox size (x,y,z) m: {_fmt_vec(dims, 2)} | center: {_fmt_vec(center, 2)}"
    )})
    return {"content": content, "isError": False}


_SHEET_MAX = 1536  # longest sheet side; larger images are downscaled by the client anyway
_SHEET_GAP = 6


def _contact_sheet(rendered, cols, rows, tile, out_path) -> bool:
    """Tile square PNGs row by row (top-left first) into one PNG. Returns True if views got text labels."""
    import numpy as np

    w = cols * tile + _SHEET_GAP * (cols - 1)
    h = rows * tile + _SHEET_GAP * (rows - 1)
    canvas = np.full((h, w, 4), (0.08, 0.08, 0.08, 1.0), dtype=np.float32)
    for i, (_view, path) in enumerate(rendered):
        img = bpy.data.images.load(path, check_existing=False)
        try:
            px = np.empty(img.size[0] * img.size[1] * 4, dtype=np.float32)
            img.pixels.foreach_get(px)
            px = px.reshape(img.size[1], img.size[0], 4)[:tile, :tile]
        finally:
            bpy.data.images.remove(img)
        r, c = divmod(i, cols)
        y0 = h - (r + 1) * tile - r * _SHEET_GAP  # Blender pixel rows start at the bottom
        x0 = c * (tile + _SHEET_GAP)
        canvas[y0:y0 + px.shape[0], x0:x0 + px.shape[1]] = px
    out = bpy.data.images.new("_mcp_sheet", w, h, alpha=True)
    try:
        out.pixels.foreach_set(canvas.ravel())
        out.filepath_raw = out_path
        out.file_format = "PNG"
        out.save()
    finally:
        bpy.data.images.remove(out)
    try:  # labels: draw each view name into the saved image
        import blf
        import imbuf

        buf = imbuf.load(out_path)
        size = max(12, tile // 18)
        with blf.bind_imbuf(0, buf):
            blf.size(0, size)
            blf.color(0, 1.0, 1.0, 1.0, 1.0)
            for i, (view, _path) in enumerate(rendered):
                r, c = divmod(i, cols)
                blf.position(0, c * (tile + _SHEET_GAP) + size // 2, h - r * (tile + _SHEET_GAP) - int(size * 1.4), 0)
                blf.draw_buffer(0, view)
        imbuf.write(buf, filepath=out_path)
        return True
    except Exception:  # noqa: BLE001 - labels are a nicety; the text block lists the order
        return False


def _sky_gradient(tree, bg):
    """Neutral procedural studio sky: dark floor -> grey horizon -> soft cool zenith (no HDRI needed)."""
    nodes, links = tree.nodes, tree.links
    coord = nodes.new("ShaderNodeTexCoord")
    sep = nodes.new("ShaderNodeSeparateXYZ")
    ramp = nodes.new("ShaderNodeValToRGB")
    links.new(coord.outputs["Generated"], sep.inputs[0])
    links.new(sep.outputs["Z"], ramp.inputs["Fac"])
    els = ramp.color_ramp.elements
    # World "Generated" is the view direction; Z < 0 (below horizon) clamps to the floor colour.
    els[0].position, els[0].color = 0.0, (0.14, 0.14, 0.145, 1.0)
    els[1].position, els[1].color = 1.0, (0.55, 0.6, 0.68, 1.0)
    mid = els.new(0.08)
    mid.color = (0.4, 0.41, 0.42, 1.0)
    links.new(ramp.outputs["Color"], bg.inputs["Color"])
    bg.inputs["Strength"].default_value = 0.8


def _ancestors(obj):
    p = obj.parent
    while p is not None:
        yield p
        p = p.parent


def _validate_mesh(obj, max_tris) -> tuple[list, list, list, dict]:
    errors, warnings, infos = [], [], []
    stats = {}

    sx, sy, sz = obj.scale
    if obj.matrix_world.determinant() < 0:
        errors.append("Negative scale: normals will be flipped on export. Apply scale (Ctrl+A).")
    elif any(abs(s - 1.0) > 1e-4 for s in (sx, sy, sz)):
        warnings.append(f"Unapplied scale {_fmt_vec(obj.scale)}: apply it so physics/normals/texel density are predictable.")
    if any(abs(a) > 1e-4 for a in obj.rotation_euler) and obj.parent is None:
        infos.append("Unapplied rotation (fine for placed instances, apply for a reusable asset).")

    me = obj.data
    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        bm.edges.ensure_lookup_table()
        boundary = sum(1 for e in bm.edges if len(e.link_faces) == 1)
        nonmanifold = sum(1 for e in bm.edges if len(e.link_faces) > 2)
        inconsistent = 0
        for e in bm.edges:
            if len(e.link_loops) == 2 and e.link_loops[0].vert == e.link_loops[1].vert:
                inconsistent += 1
        loose_verts = sum(1 for v in bm.verts if not v.link_edges)
        loose_edges = sum(1 for e in bm.edges if not e.link_faces)
        zero_faces = sum(1 for f in bm.faces if f.calc_area() < 1e-10)
        ngons = sum(1 for f in bm.faces if len(f.verts) > 4)
        doubles = len(bmesh.ops.find_doubles(bm, verts=list(bm.verts), dist=1e-5)["targetmap"])
    finally:
        bm.free()

    if nonmanifold:
        errors.append(f"{nonmanifold} non-manifold edges (shared by >2 faces).")
    if inconsistent:
        errors.append(f"{inconsistent} edges with inconsistent face winding: recalculate normals (Shift+N).")
    if boundary:
        infos.append(f"{boundary} open boundary edges (fine for planes/decals; holes in solids show as see-through).")
    if loose_verts or loose_edges:
        warnings.append(f"Loose geometry: {loose_verts} verts, {loose_edges} edges.")
    if zero_faces:
        warnings.append(f"{zero_faces} zero-area faces.")
    if doubles:
        warnings.append(f"{doubles} duplicate vertices (merge by distance).")
    if ngons:
        infos.append(f"{ngons} n-gons (triangulated on export; check shading on curved n-gons).")

    if not me.uv_layers:
        warnings.append("No UV map: textures need UVs (or use triplanar materials in the engine).")
    if not obj.material_slots or not any(s.material for s in obj.material_slots):
        warnings.append("No material assigned.")
    elif any(s.material is None for s in obj.material_slots):
        warnings.append("Empty material slot(s).")

    tris = _tri_count(obj)
    stats["tris"] = tris
    if max_tris and tris > max_tris:
        warnings.append(f"{tris} tris exceeds budget {max_tris}.")

    lo, hi = _world_bbox([obj])
    stats["dimensions_m"] = _fmt_vec(hi - lo, 3)
    origin = obj.matrix_world.translation
    stats["origin_height_above_base_m"] = round(origin.z - lo.z, 3)
    return errors, warnings, infos, stats


def _validate_asset(args: dict) -> dict:
    objs = [o for o in _resolve_objects(args.get("objects")) if o.type == "MESH"]
    if not objs:
        raise ToolError("No mesh objects to validate.")
    max_tris = args.get("max_tris")
    lines, total_errors, total_warnings = [], 0, 0
    for obj in objs:
        errs, warns, infos, stats = _validate_mesh(obj, max_tris)
        total_errors += len(errs)
        total_warnings += len(warns)
        status = "FAIL" if errs else ("WARN" if warns else "PASS")
        lines.append(f"[{status}] {obj.name}  tris={stats['tris']}  size={stats['dimensions_m']} m  origin_above_base={stats['origin_height_above_base_m']} m")
        lines += [f"   ERROR: {m}" for m in errs]
        lines += [f"   warn:  {m}" for m in warns]
        lines += [f"   info:  {m}" for m in infos]
    verdict = "FAIL" if total_errors else ("PASS with warnings" if total_warnings else "PASS")
    lines.insert(0, f"Validation: {verdict} ({len(objs)} objects, {total_errors} errors, {total_warnings} warnings)")
    return text("\n".join(lines))


def _export_glb(args: dict) -> dict:
    path = os.path.abspath(os.path.expanduser(args.get("filepath") or ""))
    if not path.lower().endswith(".glb"):
        raise ToolError("filepath must be an absolute path ending in .glb")
    coll_name = args.get("collection")
    if coll_name:
        coll = bpy.data.collections.get(coll_name)
        if coll is None:
            raise ToolError(f"Collection not found: {coll_name!r}")
        objs = list(coll.all_objects)
    else:
        objs = _resolve_objects(args.get("objects"), meshes_only=False)
        # include children so assembled assets export whole
        extra = []
        for o in objs:
            extra += [c for c in o.children_recursive if c not in objs]
        objs += extra
    if not objs:
        raise ToolError("Nothing to export.")

    view_layer = bpy.context.view_layer
    prev_selected = [o for o in view_layer.objects if o.select_get()]
    prev_active = view_layer.objects.active
    prev_hidden = []
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        for o in view_layer.objects:
            o.select_set(False)
        for o in objs:
            if o.name not in view_layer.objects:
                continue
            if o.hide_get():
                o.hide_set(False)
                prev_hidden.append(o)
            o.select_set(True)
        view_layer.objects.active = objs[0] if objs[0].name in view_layer.objects else None
        options = {
            "filepath": path,
            "export_format": "GLB",
            "use_selection": True,
            "export_apply": bool(args.get("apply_modifiers", True)),
            "export_yup": True,
        }
        options.update(args.get("extra_options") or {})
        result = bpy.ops.export_scene.gltf(**options)
    finally:
        for o in view_layer.objects:
            o.select_set(False)
        for o in prev_hidden:
            o.hide_set(True)
        for o in prev_selected:
            try:
                o.select_set(True)
            except ReferenceError:
                pass
        view_layer.objects.active = prev_active

    if "FINISHED" not in result or not os.path.exists(path):
        raise ToolError(f"Export failed: {result}")
    size_kb = os.path.getsize(path) / 1024
    tris = sum(_tri_count(o) for o in objs)
    return text(f"Exported {len(objs)} objects ({tris} tris) to {path} ({size_kb:.1f} KB).")


def _import_model(args: dict) -> dict:
    path = os.path.abspath(os.path.expanduser(args.get("filepath") or ""))
    if not os.path.isfile(path):
        raise ToolError(f"File not found: {path}")
    ext = os.path.splitext(path)[1].lower()
    before = set(bpy.data.objects)
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=path)
    elif ext == ".stl":
        bpy.ops.wm.stl_import(filepath=path)
    elif ext == ".ply":
        bpy.ops.wm.ply_import(filepath=path)
    else:
        raise ToolError(f"Unsupported format: {ext}")
    new = [o for o in bpy.data.objects if o not in before]
    return text(f"Imported {len(new)} objects: {[o.name for o in new]}")


# map -> (cycles bake type, colorspace)
_BAKE_MAPS = {
    "normal": ("NORMAL", "Non-Color"),
    "ao": ("AO", "Non-Color"),
    "curvature": ("EMIT", "Non-Color"),
    "roughness": ("ROUGHNESS", "Non-Color"),
    "base_color": ("DIFFUSE", "sRGB"),
    "mask": (None, "Non-Color"),  # composed from ao + curvature
}


def _mesh_object(name, role):
    obj = bpy.data.objects.get(name or "")
    if obj is None:
        raise ToolError(f"{role} object not found: {name!r}")
    if obj.type != "MESH":
        raise ToolError(f"{role} {name!r} is a {obj.type}, not a MESH.")
    return obj


def _curvature_material():
    """Emission shader showing Cycles Pointiness remapped so mild convex/concave reads as 0..1 (0.5 = flat)."""
    mat = bpy.data.materials.new("_mcp_bake_curvature")
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    for n in list(nodes):
        nodes.remove(n)
    out = nodes.new("ShaderNodeOutputMaterial")
    emit = nodes.new("ShaderNodeEmission")
    geo = nodes.new("ShaderNodeNewGeometry")
    rng = nodes.new("ShaderNodeMapRange")
    rng.clamp = True
    rng.inputs["From Min"].default_value = 0.45
    rng.inputs["From Max"].default_value = 0.55
    links.new(geo.outputs["Pointiness"], rng.inputs["Value"])
    links.new(rng.outputs["Result"], emit.inputs["Color"])
    links.new(emit.outputs["Emission"], out.inputs["Surface"])
    return mat


def _image_pixels(img):
    import numpy as np
    arr = np.empty(img.size[0] * img.size[1] * 4, dtype=np.float32)
    img.pixels.foreach_get(arr)
    return arr.reshape(-1, 4)


def _bake_stats(px) -> tuple[str, bool]:
    rgb = px[:, :3]
    parts = [f"{c}[{rgb[:, i].min():.3f}/{rgb[:, i].mean():.3f}/{rgb[:, i].max():.3f}]" for i, c in enumerate("RGB")]
    uniform = float(rgb.std(axis=0).max()) < 0.01
    return "min/mean/max " + " ".join(parts), uniform


def _bake_maps(args: dict) -> dict:
    import numpy as np

    scene = _scene()
    view_layer = bpy.context.view_layer
    target = _mesh_object(args.get("target"), "Target")
    source = _mesh_object(args["source"], "Source") if args.get("source") else None
    if source is target:
        raise ToolError("source and target must be different objects (omit source to bake from the target).")
    maps = list(dict.fromkeys(args.get("maps") or ["normal", "ao"]))
    unknown = [m for m in maps if m not in _BAKE_MAPS]
    if unknown:
        raise ToolError(f"Unknown maps: {unknown}. Valid: {list(_BAKE_MAPS)}")
    out_dir = args.get("output_dir") or ""
    if not os.path.isabs(os.path.expanduser(out_dir)):
        raise ToolError("output_dir must be an absolute path.")
    out_dir = os.path.expanduser(out_dir)
    os.makedirs(out_dir, exist_ok=True)

    uv_layers = target.data.uv_layers
    if not uv_layers:
        raise ToolError(f"Target {target.name!r} has no UV map. Unwrap it first (e.g. bpy.ops.uv.smart_project).")
    uv_name = args.get("uv_map")
    if uv_name and uv_name not in uv_layers:
        raise ToolError(f"UV map {uv_name!r} not on {target.name!r}. Available: {[u.name for u in uv_layers]}")
    if getattr(scene, "cycles", None) is None:
        raise ToolError("bake_maps needs the Cycles add-on, which is not available.")

    res = max(16, min(8192, int(args.get("resolution") or 1024)))
    margin = max(0, int(args.get("margin", 8)))
    samples = max(1, int(args.get("samples") or 32))
    extrusion = float(args.get("cage_extrusion", 0.05))
    max_ray = float(args.get("max_ray_distance", 0.0))

    # primitive bakes needed (mask is composed from ao + curvature)
    bakes = [m for m in maps if m != "mask"]
    if "mask" in maps:
        bakes += [m for m in ("ao", "curvature") if m not in bakes]

    render, bake_cfg = scene.render, scene.render.bake
    restore = [
        (render, "engine"), (scene.cycles, "samples"), (scene.cycles, "bake_type"),
        (bake_cfg, "use_selected_to_active"), (bake_cfg, "cage_extrusion"), (bake_cfg, "max_ray_distance"),
        (bake_cfg, "margin"), (bake_cfg, "normal_space"), (bake_cfg, "normal_r"), (bake_cfg, "normal_g"),
        (bake_cfg, "normal_b"), (bake_cfg, "use_pass_direct"), (bake_cfg, "use_pass_indirect"),
        (bake_cfg, "use_pass_color"), (bake_cfg, "target"),
        (view_layer.objects, "active"), (uv_layers, "active"),
    ]
    selected = [o for o in view_layer.objects if o.select_get()]
    temp_images, temp_nodes, temp_mats = [], [], []
    slot_restore = []   # (obj, index, material)
    appended = []       # objects that got a temp slot appended to their mesh
    fixed_slots = []    # target slots that were empty and got a temp material
    pixels, lines = {}, []

    def ensure_material(obj):
        if not obj.material_slots:
            mat = bpy.data.materials.new("_mcp_bake_temp")
            mat.use_nodes = True
            temp_mats.append(mat)
            obj.data.materials.append(mat)
            appended.append(obj)

    def set_bake_image(img):
        """Make `img` the selected+active Image Texture node in every target material."""
        for slot in target.material_slots:
            mat = slot.material
            if mat is None or mat.node_tree is None:
                continue
            node = next((n for n in temp_nodes if n.id_data == mat.node_tree), None)
            if node is None:
                node = mat.node_tree.nodes.new("ShaderNodeTexImage")
                node.name = node.label = "_mcp_bake"
                temp_nodes.append(node)
            for n in mat.node_tree.nodes:
                n.select = False
            node.image = img
            node.select = True
            mat.node_tree.nodes.active = node

    def swap_materials(obj, mat):
        for i, slot in enumerate(obj.material_slots):
            slot_restore.append((obj, i, slot.material))
            slot.material = mat

    def unswap():
        while slot_restore:
            obj, i, mat = slot_restore.pop()
            obj.material_slots[i].material = mat

    with _saved_attrs(restore):
        try:
            # Empty slots break baking; give every target slot a material.
            for i, slot in enumerate(target.material_slots):
                if slot.material is None:
                    m = bpy.data.materials.new("_mcp_bake_temp")
                    m.use_nodes = True
                    temp_mats.append(m)
                    fixed_slots.append((target, i, None))
                    slot.material = m
            ensure_material(target)
            if source is not None:
                ensure_material(source)
            if uv_name:
                uv_layers.active = uv_layers[uv_name]

            render.engine = "CYCLES"
            scene.cycles.samples = samples
            for o in selected:
                o.select_set(False)
            for o in (source, target):
                if o is None:
                    continue
                if not o.visible_get(view_layer=view_layer):
                    raise ToolError(f"{o.name!r} is hidden or excluded from the view layer; baking needs it visible.")
                o.select_set(True)
            view_layer.objects.active = target

            for name in bakes:
                bake_type, colorspace = _BAKE_MAPS[name]
                # alpha starts at 0 and the bake writes 1, which marks UV coverage for the stats
                img = bpy.data.images.new(f"_mcp_bake_{name}", res, res, alpha=True)
                img.colorspace_settings.name = colorspace
                img.generated_color = (0.5, 0.5, 1.0, 0.0) if name == "normal" else (0.0, 0.0, 0.0, 0.0)
                temp_images.append(img)
                set_bake_image(img)
                kwargs = dict(
                    type=bake_type, margin=margin, use_clear=True, target="IMAGE_TEXTURES",
                    use_selected_to_active=source is not None,
                )
                if source is not None:
                    kwargs.update(cage_extrusion=extrusion, max_ray_distance=max_ray)
                if name == "normal":
                    kwargs.update(normal_space="TANGENT", normal_r="POS_X", normal_g="POS_Y", normal_b="POS_Z")
                elif name == "base_color":
                    kwargs.update(pass_filter={"COLOR"})
                if name == "curvature":
                    curv = _curvature_material()
                    temp_mats.append(curv)
                    swap_materials(source or target, curv)
                    if source is None:
                        set_bake_image(img)  # target's materials are now the curvature material
                t0 = time.perf_counter()
                try:
                    bpy.ops.object.bake(**kwargs)
                except RuntimeError as exc:
                    raise ToolError(f"Bake '{name}' failed: {exc}") from exc
                finally:
                    unswap()
                pixels[name] = (_image_pixels(img), time.perf_counter() - t0, img)

            if "mask" in maps:
                t0 = time.perf_counter()
                ao_px = pixels["ao"][0]
                ao, curv = ao_px[:, 0], pixels["curvature"][0][:, 0]
                dirt = np.clip((1.0 - ao - 0.05) * 2.5, 0.0, 1.0)
                packed = np.stack([ao, curv, dirt, ao_px[:, 3]], axis=1).astype(np.float32)
                img = bpy.data.images.new("_mcp_bake_mask", res, res, alpha=True)
                img.colorspace_settings.name = "Non-Color"
                temp_images.append(img)
                img.pixels.foreach_set(packed.ravel())
                img.update()
                pixels["mask"] = (packed, time.perf_counter() - t0 + pixels["ao"][1] + pixels["curvature"][1], img)

            # Most bake types leave unbaked texels at alpha 0; NORMAL writes alpha 1 everywhere, so share
            # the first informative coverage mask (all True if none) across maps.
            masks = [pixels[n][0][:, 3] > 0.5 for n in bakes]
            mask = next((m for m in masks if not m.all()), masks[0])
            warn = 0
            for name in maps:
                px, secs, img = pixels[name]
                covered = px[mask]
                coverage = len(covered) / max(1, len(px))
                stats, uniform = _bake_stats(covered if len(covered) else px)
                opaque = px.copy()
                opaque[:, 3] = 1.0  # write opaque PNGs; unbaked texels keep the clear colour
                img.pixels.foreach_set(opaque.ravel())
                path = os.path.join(out_dir, f"{target.name}_{name}.png")
                img.filepath_raw = path
                img.file_format = "PNG"
                img.save()
                warn += uniform
                flag = "  WARN near-uniform (blank bake? check UVs, cage_extrusion, source overlap)" if uniform else ""
                lines.append(f"{name}: {path} ({res}px, {secs:.2f}s, {coverage:.0%} UV coverage) {stats}{flag}")
        finally:
            unswap()
            for obj, i, mat in reversed(fixed_slots):
                obj.material_slots[i].material = mat
            for obj in appended:
                # had no slots before; clear() also resyncs the object's slot count (pop() leaves a stale slot)
                obj.data.materials.clear()
            for node in temp_nodes:
                try:
                    node.id_data.nodes.remove(node)
                except (ReferenceError, RuntimeError):
                    pass
            for mat in temp_mats:
                bpy.data.materials.remove(mat)
            for img in temp_images:
                bpy.data.images.remove(img)
            for o in view_layer.objects:
                o.select_set(o in selected)

    mode = f"selected-to-active from {source.name!r} (cage {extrusion}, max ray {max_ray})" if source else "from itself"
    head = f"Baked {len(maps)} maps onto {target.name!r} {mode}, {samples} samples, margin {margin}px:"
    if warn:
        head += f" {warn} WARN"
    return text("\n".join([head] + lines))


_DISPATCH = {
    "execute_python": _execute_python,
    "get_scene_info": _get_scene_info,
    "get_object_info": _get_object_info,
    "render_preview": _render_preview,
    "bake_maps": _bake_maps,
    "validate_asset": _validate_asset,
    "export_glb": _export_glb,
    "import_model": _import_model,
}
