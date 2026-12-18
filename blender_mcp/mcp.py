"""JSON-RPC / MCP method handling. Runs on Blender's main thread."""

from __future__ import annotations

import traceback

from . import tools

SERVER_NAME = "blender-mcp-server"
SERVER_VERSION = "1.0.0"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

INSTRUCTIONS = (
    "Blender MCP: build and inspect 3D assets in a live Blender session. "
    "Work in a loop: execute_python to build, render_preview to look at the result "
    "(clay style for form, material style for surfaces), validate_asset before export_glb. "
    "Blender is Z-up, metres; glTF export converts to Y-up for game engines."
)


def error_response(req_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _result(req_id, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def handle_request(payload: dict) -> dict:
    req_id = payload.get("id")
    method = payload.get("method", "")
    params = payload.get("params") or {}

    if method == "initialize":
        requested = params.get("protocolVersion", "")
        version = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        return _result(req_id, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        })
    if method == "ping":
        return _result(req_id, {})
    if method == "tools/list":
        return _result(req_id, {"tools": tools.definitions()})
    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        try:
            return _result(req_id, tools.call(name, args))
        except tools.ToolError as exc:
            return _result(req_id, tools.error(str(exc)))
        except Exception:
            return _result(req_id, tools.error(traceback.format_exc()))
    return error_response(req_id, -32601, f"Method not found: {method}")
