"""Blender MCP: an embedded Model Context Protocol server for Blender.

Exposes modelling, preview rendering, validation and glTF export tools over
Streamable HTTP at http://127.0.0.1:<port>/mcp. No external dependencies.
"""

bl_info = {
    "name": "Blender MCP Server",
    "author": "Ravindu",
    "version": (1, 0, 0),
    "blender": (4, 2, 0),
    "location": "3D Viewport > Sidebar > MCP",
    "description": "Embedded MCP server: lets AI agents model, render previews, validate and export glTF.",
    "category": "Development",
}

import bpy

from . import server

DEFAULT_PORT = 9100
PUMP_INTERVAL_S = 0.05


def _addon_prefs():
    addon = bpy.context.preferences.addons.get(__package__)
    return addon.preferences if addon else None


def _pump_timer():
    server.pump()
    return PUMP_INTERVAL_S if server.is_running() else None


def start_server(port: int | None = None) -> None:
    prefs = _addon_prefs()
    port = port or (prefs.port if prefs else DEFAULT_PORT)
    server.start(port)
    if not bpy.app.background and not bpy.app.timers.is_registered(_pump_timer):
        bpy.app.timers.register(_pump_timer, first_interval=PUMP_INTERVAL_S, persistent=True)


def stop_server() -> None:
    server.stop()
    if bpy.app.timers.is_registered(_pump_timer):
        bpy.app.timers.unregister(_pump_timer)


class BlenderMcpPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    port: bpy.props.IntProperty(name="Port", default=DEFAULT_PORT, min=1024, max=65535)
    auto_start: bpy.props.BoolProperty(name="Start server when Blender opens", default=True)

    def draw(self, context):
        col = self.layout.column()
        col.prop(self, "port")
        col.prop(self, "auto_start")
        col.label(text=f"Endpoint: http://127.0.0.1:{self.port}/mcp")


class MCP_OT_start(bpy.types.Operator):
    bl_idname = "mcp.start_server"
    bl_label = "Start MCP Server"

    def execute(self, context):
        try:
            start_server()
        except OSError as exc:
            self.report({"ERROR"}, f"Could not start: {exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


class MCP_OT_stop(bpy.types.Operator):
    bl_idname = "mcp.stop_server"
    bl_label = "Stop MCP Server"

    def execute(self, context):
        stop_server()
        return {"FINISHED"}


class MCP_PT_panel(bpy.types.Panel):
    bl_label = "MCP Server"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MCP"

    def draw(self, context):
        prefs = _addon_prefs()
        port = prefs.port if prefs else DEFAULT_PORT
        col = self.layout.column()
        if server.is_running():
            col.label(text="Running", icon="CHECKMARK")
            col.label(text=f"127.0.0.1:{port}/mcp")
            col.operator(MCP_OT_stop.bl_idname, icon="PAUSE")
        else:
            col.label(text="Stopped", icon="CANCEL")
            col.operator(MCP_OT_start.bl_idname, icon="PLAY")


_classes = (BlenderMcpPreferences, MCP_OT_start, MCP_OT_stop, MCP_PT_panel)


def _deferred_autostart():
    prefs = _addon_prefs()
    if prefs is None or prefs.auto_start:
        try:
            start_server()
        except OSError as exc:
            print(f"[Blender MCP] Auto-start failed: {exc}")
    return None


def register():
    for cls in _classes:
        bpy.utils.register_class(cls)
    # Background mode is driven by scripts/serve_background.py instead.
    if not bpy.app.background:
        bpy.app.timers.register(_deferred_autostart, first_interval=0.5)


def unregister():
    stop_server()
    for cls in reversed(_classes):
        bpy.utils.unregister_class(cls)
