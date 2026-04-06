"""MCP server exposing pipeline management tools.

Registers tools that allow any MCP-compatible client (Claude Desktop,
VS Code, etc.) to inspect pipeline runs, review agent decisions, and
approve or reject pending actions -- all without direct database access.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

from src.config import configure_logging, get_settings
from src.db.session import init_engine
from src.mcp import tools as pipeline_tools

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_pipeline_runs",
        "description": "List recent pipeline runs with optional status filter (pending, running, completed, failed)",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 20, "description": "Max runs to return"},
                "status_filter": {
                    "type": "string",
                    "enum": ["pending", "running", "completed", "failed", "cancelled"],
                    "description": "Filter by pipeline status",
                },
            },
        },
    },
    {
        "name": "get_pipeline_status",
        "description": "Get detailed status of a specific pipeline run including all stages",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "UUID of the pipeline run"},
            },
            "required": ["run_id"],
        },
    },
    {
        "name": "list_agent_decisions",
        "description": "Query agent decisions with filters for run_id, agent_type (schema_drift, quality_fix, routing), and status",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "Filter by pipeline run UUID"},
                "agent_type": {
                    "type": "string",
                    "enum": ["schema_drift", "quality_fix", "routing"],
                    "description": "Filter by agent type",
                },
                "status_filter": {
                    "type": "string",
                    "enum": ["pending", "approved", "executed", "rejected", "escalated"],
                    "description": "Filter by decision status",
                },
                "limit": {"type": "integer", "default": 50},
            },
        },
    },
    {
        "name": "approve_pending_action",
        "description": "Approve a tier-2 escalated agent decision so it can be executed",
        "inputSchema": {
            "type": "object",
            "properties": {
                "decision_id": {"type": "string", "description": "UUID of the decision to approve"},
                "approved_by": {"type": "string", "default": "mcp_operator", "description": "Who is approving"},
            },
            "required": ["decision_id"],
        },
    },
    {
        "name": "reject_pending_action",
        "description": "Reject a pending or escalated agent decision",
        "inputSchema": {
            "type": "object",
            "properties": {
                "decision_id": {"type": "string", "description": "UUID of the decision to reject"},
                "rejected_by": {"type": "string", "default": "mcp_operator", "description": "Who is rejecting"},
            },
            "required": ["decision_id"],
        },
    },
    {
        "name": "trigger_pipeline_run",
        "description": "Start a new pipeline run for a given data source",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_name": {"type": "string", "description": "Logical name of the data source"},
                "config": {"type": "object", "description": "Runtime config overrides", "default": {}},
            },
            "required": ["source_name"],
        },
    },
]

TOOL_HANDLERS = {
    "list_pipeline_runs": pipeline_tools.list_pipeline_runs,
    "get_pipeline_status": pipeline_tools.get_pipeline_status,
    "list_agent_decisions": pipeline_tools.list_agent_decisions,
    "approve_pending_action": pipeline_tools.approve_pending_action,
    "reject_pending_action": pipeline_tools.reject_pending_action,
    "trigger_pipeline_run": pipeline_tools.trigger_pipeline_run,
}


def create_mcp_server() -> Server:
    """Build and configure the MCP server with all pipeline tools.

    Separates tool definition from tool execution so that the server
    metadata can be introspected without invoking any database calls.
    """
    server = Server("agentic-data-pipeline")

    @server.list_tools()
    async def handle_list_tools() -> list[Tool]:
        return [
            Tool(
                name=defn["name"],
                description=defn["description"],
                inputSchema=defn["inputSchema"],
            )
            for defn in TOOL_DEFINITIONS
        ]

    @server.call_tool()
    async def handle_call_tool(name: str, arguments: dict[str, Any] | None) -> list[TextContent]:
        handler = TOOL_HANDLERS.get(name)
        if handler is None:
            return [TextContent(type="text", text=json.dumps({"error": f"Unknown tool: {name}"}))]

        args = arguments or {}
        result = await handler(**args)
        return [TextContent(type="text", text=json.dumps(result, default=str))]

    return server


async def run_mcp_server() -> None:
    """Entry point for running the MCP server over stdio.

    Initialises logging and the database engine before starting
    the server so that tool handlers have access to both.
    """
    settings = get_settings()
    configure_logging(settings.log_level)
    init_engine(settings.database_url)

    server = create_mcp_server()

    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())
