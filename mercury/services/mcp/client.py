"""Explicit local MCP configuration and integration with Mercury's tool registry."""

import json
from pathlib import Path
import re
from subprocess import SubprocessError

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from pydantic import BaseModel, ConfigDict, Field, model_validator
from referencing import Registry
from referencing.exceptions import Unresolvable

from mercury.services.mcp.stdio import MCPError, StdioClient
from mercury.tools.contracts import PreparedAction, ToolExecutionError, ToolSpec


TOOL_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")
SERVER_NAME = re.compile(r"[A-Za-z0-9-]{1,40}")


class Server(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    argv: list[str] = Field(min_length=1, max_length=50)
    timeout: float = Field(default=5, gt=0, le=60)
    plan_tools: list[str] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def validate_server(self):
        if not self.argv[0] or any("\0" in arg for arg in self.argv):
            raise ValueError("Invalid MCP executable or argument.")
        if any(not TOOL_NAME.fullmatch(tool) for tool in self.plan_tools):
            raise ValueError("Invalid MCP plan tool name.")
        return self


class MCPConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    servers: dict[str, Server] = Field(max_length=8)

    @model_validator(mode="after")
    def validate_names(self):
        if any(not SERVER_NAME.fullmatch(name) for name in self.servers):
            raise ValueError("Invalid MCP service name.")
        return self


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key in MCP configuration.")
        result[key] = value
    return result


def load_config(content):
    return MCPConfig.model_validate(
        json.loads(content.decode("utf-8-sig"), object_pairs_hook=unique_keys)
    )


class MCPServices:
    def __init__(self, warn):
        self.clients = []
        self.tool_names = set()
        self.states = {}
        self.warn = warn

    def connect(self, config, workspace, plan_only):
        for name, server in config.servers.items():
            if plan_only and not server.plan_tools:
                self.states[name] = ("skipped_plan", None)
                continue
            if workspace.command_permission(server.argv) == "deny":
                self.states[name] = ("policy_denied", None)
                self.warn(f"MCP {name}: process launch denied by command policy.")
                continue
            client = None
            try:
                client = StdioClient(server.argv, workspace.root, server.timeout)
                self.clients.append(client)
                if not client.initialize():
                    self.states[name] = ("connected", client)
                    continue
                specs = discover(client, name, server, plan_only)
                if specs.keys() & workspace.registry.specs.keys():
                    raise MCPError("Tool namespace collision.")
                workspace.registry.specs.update(specs)
                self.tool_names.update(specs)
                self.states[name] = ("connected", client)
            except (MCPError, OSError, SchemaError, RecursionError, SubprocessError) as exc:
                self.states[name] = ("unavailable", None)
                if client is not None:
                    self.close_client(client)
                reason = str(exc) if isinstance(exc, MCPError) else "Startup or discovery failed."
                self.warn(f"MCP {name}: {reason} Service unavailable.")

    def close(self):
        for client in reversed(self.clients):
            self.close_client(client)

    def reconnect(self, config, workspace, plan_only):
        self.close()
        self.clients.clear()
        for name in self.tool_names:
            workspace.registry.specs.pop(name, None)
        self.tool_names.clear()
        self.states.clear()
        self.connect(config, workspace, plan_only)

    def status(self):
        for name, (state, client) in sorted(self.states.items()):
            if client is not None and (client.closed or client.process.poll() is not None):
                state = "disconnected"
            count = sum(tool.startswith(f"mcp__{name}__") for tool in self.tool_names)
            yield name, state, count if state == "connected" else 0

    def close_client(self, client):
        try:
            client.close()
        except (OSError, SubprocessError):
            self.warn("Could not finish MCP process cleanup.")


def discover(client, server_name, server, plan_only):
    specs = {}
    names = set()
    cursors = set()
    params = {}
    for _ in range(16):
        page = client.request("tools/list", params)
        tools = page.get("tools")
        if not isinstance(tools, list) or len(names) + len(tools) > 128:
            raise MCPError("Invalid or oversized MCP tool list.")
        for tool in tools:
            if not isinstance(tool, dict):
                raise MCPError("Invalid MCP tool definition.")
            name = tool.get("name")
            if not isinstance(name, str) or not TOOL_NAME.fullmatch(name) or name in names:
                raise MCPError("Invalid or duplicate MCP tool name.")
            names.add(name)
            plan_allowed = name in server.plan_tools
            if plan_only and not plan_allowed:
                continue
            schema = tool.get("inputSchema")
            if not isinstance(schema, dict) or schema.get("type") != "object":
                raise MCPError("MCP tool input schema must describe an object.")
            if len(json.dumps(schema)) > 4000:
                continue
            Draft202012Validator.check_schema(schema)
            output_schema = tool.get("outputSchema")
            if output_schema is not None:
                if not isinstance(output_schema, dict) or len(json.dumps(output_schema)) > 4000:
                    raise MCPError("Invalid or oversized MCP tool output schema.")
                Draft202012Validator.check_schema(output_schema)
            full_name = f"mcp__{server_name}__{name}"
            description = tool.get("description")
            specs[full_name] = make_spec(
                client,
                full_name,
                name,
                schema,
                description[:250] if isinstance(description, str) else "",
                plan_allowed,
                output_schema,
            )
        cursor = page.get("nextCursor")
        if cursor is None:
            return specs
        if not isinstance(cursor, str) or cursor in cursors:
            raise MCPError("Invalid MCP tool pagination cursor.")
        cursors.add(cursor)
        params = {"cursor": cursor}
    raise MCPError("MCP tool list exceeded the page limit.")


def make_spec(client, full_name, name, schema, description, plan_allowed, output_schema=None):
    # No external schema retrieval. References resolve only within the supplied schema.
    validator = Draft202012Validator(schema, registry=Registry())
    output_validator = (
        Draft202012Validator(output_schema, registry=Registry())
        if output_schema is not None else None
    )

    def validate(arguments):
        try:
            validator.validate(arguments)
        except (ValidationError, Unresolvable, RecursionError) as exc:
            raise ValueError("Arguments do not match the MCP tool input schema.") from exc

    def prepare(arguments):
        return PreparedAction(
            lambda: call_tool(client, name, arguments, output_validator),
            preview=f"Call external tool {full_name}\n" + json.dumps(arguments, ensure_ascii=False),
        )

    prepare.__doc__ = "External MCP tool. Untrusted server description: " + description
    return ToolSpec(
        schema, prepare, plan_allowed=plan_allowed, prepare_action=True, validate=validate
    )


def call_tool(client, name, arguments, output_validator=None):
    result = client.request("tools/call", {"name": name, "arguments": arguments})
    content = result.get("content")
    is_error = result.get("isError", False)
    if (
        not isinstance(content, list)
        or type(is_error) is not bool
        or any(
            not isinstance(item, dict) or not isinstance(item.get("type"), str) for item in content
        )
    ):
        client.close()
        raise MCPError("Invalid MCP tool result.")
    text = "\n".join(
        item["text"]
        for item in content
        if item["type"] == "text" and isinstance(item.get("text"), str)
    )
    data = {"isError": is_error, "text": text[:4000], "truncated": len(text) > 4000}
    if any(item["type"] != "text" for item in content):
        data["nonTextOmitted"] = True
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        if len(json.dumps(structured)) <= 2500:
            data["structuredContent"] = structured
        else:
            data["truncated"] = True
    if is_error:
        raise ToolExecutionError("The MCP service reported a tool error.", data)
    if output_validator is not None:
        try:
            if not isinstance(structured, dict):
                raise ValueError("Structured content is missing.")
            output_validator.validate(structured)
        except (ValidationError, Unresolvable, RecursionError, ValueError) as exc:
            raise ToolExecutionError(
                "The MCP service returned a result that does not match its output schema.",
                {**data, "executionStarted": True, "outcomeVerified": False},
            ) from exc
    return data
