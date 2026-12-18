"""End-to-end smoke test against a running Blender MCP server.

    blender --background --factory-startup --python scripts/serve_background.py -- --port 9100 &
    python3 tests/smoke_test.py [--port 9100] [--out /tmp/blender-mcp-smoke]

Exercises every tool plus the transport's security checks. Exits non-zero on failure.
"""

import argparse
import base64
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, default=9100)
parser.add_argument("--out", default=os.path.join(tempfile.gettempdir(), "blender-mcp-smoke"))
opts = parser.parse_args()
URL = f"http://127.0.0.1:{opts.port}/mcp"
os.makedirs(opts.out, exist_ok=True)

_next_id = 0
failures = []


def post(body, headers=None):
    data = json.dumps(body).encode()
    req = urllib.request.Request(URL, data=data, method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        return exc.code, None


def rpc(method, params=None):
    global _next_id
    _next_id += 1
    status, body = post({"jsonrpc": "2.0", "id": _next_id, "method": method, "params": params or {}})
    assert status == 200, f"{method}: HTTP {status}"
    assert "error" not in body, f"{method}: {body['error']}"
    return body["result"]


def tool(_tool_name, **args):
    res = rpc("tools/call", {"name": _tool_name, "arguments": args})
    texts = "\n".join(c["text"] for c in res["content"] if c["type"] == "text")
    return res, texts


def check(label, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  -- {detail}" if detail and not cond else ""))
    if not cond:
        failures.append(label)


# --- protocol ---------------------------------------------------------------
init = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "smoke", "version": "0"}})
check("initialize negotiates protocol", init["protocolVersion"] == "2025-06-18")
check("notification gets 202", post({"jsonrpc": "2.0", "method": "notifications/initialized"})[0] == 202)
names = {t["name"] for t in rpc("tools/list")["tools"]}
expected = {"execute_python", "get_scene_info", "get_object_info", "render_preview", "bake_maps", "validate_asset", "export_glb", "import_model"}
check("tools/list has all tools", expected <= names, str(names))

# --- security ---------------------------------------------------------------
check("foreign Origin rejected", post({"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"Origin": "https://evil.example"})[0] == 403)
check("localhost Origin allowed", post({"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"Origin": "http://localhost:3000"})[0] == 200)
req = urllib.request.Request(URL, data=b'{"jsonrpc":"2.0","id":1,"method":"ping"}', method="POST", headers={"Content-Type": "text/plain"})
try:
    urllib.request.urlopen(req, timeout=10)
    plain_status = 200
except urllib.error.HTTPError as exc:
    plain_status = exc.code
check("text/plain (CSRF-able) rejected", plain_status == 415)

# --- modelling --------------------------------------------------------------
res, out = tool("execute_python", fresh=True, code="""
for o in list(bpy.data.objects):
    bpy.data.objects.remove(o, do_unlink=True)
mesh = bpy.data.meshes.new("Crate")
bm = bmesh.new()
bmesh.ops.create_cube(bm, size=1.0)
bmesh.ops.bevel(bm, geom=list(bm.edges), offset=0.06, segments=3, affect='EDGES')
bm.to_mesh(mesh); bm.free()
obj = bpy.data.objects.new("Crate", mesh)
bpy.context.scene.collection.objects.link(obj)
obj.location.z = 0.5
mat = bpy.data.materials.new("CrateMetal")
mat.use_nodes = True
bsdf = mat.node_tree.nodes["Principled BSDF"]
bsdf.inputs["Base Color"].default_value = (0.55, 0.32, 0.12, 1)
bsdf.inputs["Metallic"].default_value = 0.8
bsdf.inputs["Roughness"].default_value = 0.35
mesh.materials.append(mat)
mesh.uv_layers.new(name="UVMap")
def helper():
    return "persisted"
print("built", len(mesh.polygons), "faces")
result = obj.name
""")
check("execute_python builds mesh", not res["isError"] and "result: 'Crate'" in out, out)
res, out = tool("execute_python", code="result = helper()")
check("execute_python globals persist", "persisted" in out, out)
res, out = tool("execute_python", code="raise ValueError('boom')")
check("execute_python reports exceptions", res["isError"] and "ValueError: boom" in out)

res, out = tool("get_scene_info")
info = json.loads(out)
check("get_scene_info lists crate", any(o["name"] == "Crate" and o["tris_evaluated"] > 12 for o in info["objects"]), out[:300])
res, out = tool("get_object_info", name="Crate")
check("get_object_info material details", "CrateMetal" in out and "world_bbox" in out, out[:300])
res, _ = tool("get_object_info", name="Nope")
check("get_object_info missing object is an error", res["isError"])

res, out = tool("validate_asset", objects=["Crate"], max_tris=100000)
check("validate_asset passes clean mesh", out.startswith("Validation: PASS"), out)
tool("execute_python", code="bpy.data.objects['Crate'].scale = (2, -1, 1)")
res, out = tool("validate_asset", objects=["Crate"])
check("validate_asset catches negative scale", "FAIL" in out and "Negative scale" in out, out)
tool("execute_python", code="bpy.data.objects['Crate'].scale = (1, 1, 1)")

# --- rendering ---------------------------------------------------------------
def png_size(raw: bytes) -> tuple[int, int]:
    return int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")


res, out = tool("render_preview", objects=["Crate"], views=["iso", "front", "top", "left"], style="clay",
                resolution=1024, samples=8)
images = [c for c in res["content"] if c["type"] == "image"]
raw = base64.b64decode(images[0]["data"]) if images else b""
if raw:
    with open(os.path.join(opts.out, "crate_sheet.png"), "wb") as fh:
        fh.write(raw)
w, h = png_size(raw) if raw else (0, 0)
check("render_preview 4 views -> one sheet <= 1536 px",
      not res["isError"] and len(images) == 1 and raw[:4] == b"\x89PNG" and 0 < max(w, h) <= 1536, f"{w}x{h} {out}")
check("render_preview sheet lists the view order", "2x2 sheet" in out and "iso, front | top, left" in out, out)
for style in ("clay", "material"):
    res, out = tool("render_preview", objects=["Crate"], views=["iso", "front"], style=style, resolution=384, samples=8,
                    sheet=False)
    images = [c for c in res["content"] if c["type"] == "image"]
    ok = not res["isError"] and len(images) == 2
    for i, img in enumerate(images):
        raw = base64.b64decode(img["data"])
        ok = ok and raw[:8] == b"\x89PNG\r\n\x1a\n" and len(raw) > 2000
        with open(os.path.join(opts.out, f"crate_{style}_{i}.png"), "wb") as fh:
            fh.write(raw)
    check(f"render_preview {style} returns 2 PNGs", ok, out)
res, out = tool("render_preview", objects=["Crate"], views=["iso"], style="lookdev", resolution=192, samples=8)
images = [c for c in res["content"] if c["type"] == "image"]
ok = not res["isError"] and len(images) == 1 and base64.b64decode(images[0]["data"])[:4] == b"\x89PNG"
if images:
    with open(os.path.join(opts.out, "crate_lookdev.png"), "wb") as fh:
        fh.write(base64.b64decode(images[0]["data"]))
check("render_preview lookdev returns a PNG", ok, out)
res, out = tool("execute_python", code="s = bpy.context.scene; result = (s.render.engine, s.view_settings.view_transform)")
check("render_preview lookdev restores engine", "CYCLES" not in out, out)
res, out = tool("execute_python", code="result = [o.name for o in bpy.data.objects]")
check("render_preview leaves no temp objects", "_mcp" not in out, out)

# --- baking -----------------------------------------------------------------
res, out = tool("execute_python", code="""
def cube_uv(name, size):
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bm.loops.layers.uv.new("UVMap")
    bmesh.ops.create_cube(bm, size=size, calc_uvs=True)  # 6-face cross layout, no overlaps
    bm.to_mesh(me); bm.free()
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    return ob
low = cube_uv("BakeLow", 1.0)
high = cube_uv("BakeHigh", 1.0)
sub = high.modifiers.new("sub", "SUBSURF"); sub.levels = sub.render_levels = 4; sub.subdivision_type = "SIMPLE"
tex = bpy.data.textures.new("bake_noise", "VORONOI"); tex.noise_scale = 0.15
disp = high.modifiers.new("disp", "DISPLACE"); disp.texture = tex; disp.strength = 0.04; disp.mid_level = 0.5
result = (len(low.data.uv_layers), len(high.data.polygons))
""")
check("bake fixtures built", not res["isError"] and "result: (1," in out, out)
bake_dir = tempfile.mkdtemp(prefix="blender_mcp_bake_")
res, out = tool("bake_maps", target="BakeLow", source="BakeHigh", maps=["normal", "ao", "curvature", "mask"],
                resolution=256, samples=8, output_dir=bake_dir)
print(out)
files = [os.path.join(bake_dir, f"BakeLow_{m}.png") for m in ("normal", "ao", "curvature", "mask")]
check("bake_maps writes 4 PNGs", not res["isError"] and all(os.path.isfile(f) and os.path.getsize(f) > 200 for f in files), out)
normal_line = next((ln for ln in out.splitlines() if ln.startswith("normal:")), "")
check("bake_maps normal map not uniform", normal_line and "WARN" not in normal_line, normal_line)
res, out = tool("execute_python", code=(
    "result = (bpy.context.scene.render.engine, [m.name for m in bpy.data.materials if m.name.startswith('_mcp')],"
    " [i.name for i in bpy.data.images if i.name.startswith('_mcp')], len(bpy.data.objects['BakeLow'].material_slots))"))
check("bake_maps restores scene", "CYCLES" not in out and "_mcp" not in out and out.rstrip().endswith("0)"), out)
res, out = tool("bake_maps", target="BakeLow", output_dir=bake_dir, maps=["bogus"])
check("bake_maps rejects unknown map", res["isError"] and "Unknown maps" in out, out)
tool("execute_python", code="bpy.data.objects['BakeLow'].data.uv_layers.remove(bpy.data.objects['BakeLow'].data.uv_layers[0])")
res, out = tool("bake_maps", target="BakeLow", output_dir=bake_dir)
check("bake_maps errors without UVs", res["isError"] and "no UV map" in out, out)
tool("execute_python", code="for n in ('BakeLow', 'BakeHigh'): bpy.data.objects.remove(bpy.data.objects[n], do_unlink=True)")

# --- export / import --------------------------------------------------------
glb = os.path.join(opts.out, "crate.glb")
res, out = tool("export_glb", filepath=glb, objects=["Crate"])
check("export_glb writes file", not res["isError"] and os.path.getsize(glb) > 1000, out)
tool("execute_python", code="bpy.data.objects.remove(bpy.data.objects['Crate'], do_unlink=True)")
res, out = tool("import_model", filepath=glb)
check("import_model round-trips", "Crate" in out, out)

print(f"\nImages written to {opts.out}")
if failures:
    print(f"{len(failures)} FAILED: {failures}")
    sys.exit(1)
print("ALL PASSED")
