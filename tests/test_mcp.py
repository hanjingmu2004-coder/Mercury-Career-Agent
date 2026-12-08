"""Stdio MCP integration with real local subprocesses."""

import json
import subprocess
import sys

import pytest

from mercury.cli.main import main
from mercury.services.mcp.client import MCPServices, call_tool, discover, load_config, Server
from mercury.services.mcp.stdio import MCPError, StdioClient
from mercury.services.models.adapter import ModelAdapter
from mercury.tools.contracts import ToolCall, ToolExecutionError
from mercury.tools.workspace import Workspace


def test_output_schema_validation_preserves_execution_uncertainty():
    class Client:
        def __init__(self, result):
            self.result = result

        def request(self, method, params):
            if method == "tools/list":
                return {"tools": [{
                    "name": "calculate", "inputSchema": {"type": "object"},
                    "outputSchema": {"type": "object", "required": ["value"],
                                     "properties": {"value": {"type": "integer"}}},
                }]}
            return self.result

    client = Client({"content": [], "structuredContent": {"value": 7}})
    spec = discover(client, "service", Server(argv=["service"]), False)["mcp__service__calculate"]
    assert spec.handler({}).run()["structuredContent"] == {"value": 7}
    client.result = {"content": [], "structuredContent": {"value": "wrong"}}
    with pytest.raises(ToolExecutionError) as error:
        spec.handler({}).run()
    assert error.value.data["executionStarted"] is True
    assert error.value.data["outcomeVerified"] is False
    client.result = {"content": [], "isError": True}
    with pytest.raises(ToolExecutionError, match="reported a tool error"):
        call_tool(client, "calculate", {})


def test_timeout_sends_cancellation_before_closing():
    from queue import Queue

    client = StdioClient.__new__(StdioClient)
    client.sequence = 0
    client.timeout = 0.01
    client.incoming = Queue()
    messages = []
    client.send = lambda message, deadline: messages.append(message)
    client.close = lambda: messages.append("closed")
    with pytest.raises(MCPError, match="timed out"):
        client.request("tools/call", {"name": "example", "arguments": {}})
    assert messages[1]["method"] == "notifications/cancelled"
    assert messages[1]["params"]["requestId"] == messages[0]["id"]
    assert messages[2] == "closed"


SERVER = """
import json, pathlib, sys, time
mode = sys.argv[1]
marker = pathlib.Path(sys.argv[2])
tool = {
    "name": "echo", "description": "Echo some text",
    "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}},
                    "required": ["text"], "additionalProperties": False},
    "annotations": {"readOnlyHint": True},
}
initialized = False
try:
    for line in sys.stdin:
        q = json.loads(line)
        method = q["method"]
        if method == "notifications/initialized":
            initialized = True
            continue
        if method == "initialize":
            result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}},
                      "serverInfo": {"name": "fake", "version": "1"}}
        elif method == "tools/list":
            assert initialized
            if mode == "bad-start":
                print("not JSON", flush=True)
                break
            if not q["params"]:
                result = {"tools": [tool], "nextCursor": "page2"}
            elif mode == "duplicate":
                result = {"tools": [tool]}
            else:
                assert q["params"] == {"cursor": "page2"}
                result = {"tools": [{**tool, "name": "other"}]}
        elif method == "tools/call":
            assert initialized
            pathlib.Path(str(marker) + ".called").write_text(q["params"]["name"])
            if mode == "timeout":
                time.sleep(10)
            if mode == "disconnect":
                break
            result = {"content": [{"type": "text", "text": q["params"]["arguments"]["text"]}]}
        print(json.dumps({"jsonrpc":"2.0", "id":q["id"], "result":result}), flush=True)
finally:
    marker.write_text("stdin closed")
"""


def config(tmp_path, **servers):
    rows = {}
    for name, opts in servers.items():
        mode, allowed = opts
        rows[name] = {
            "argv": [sys.executable, "-u", "-c", SERVER, mode, str(tmp_path / name)],
            "plan_tools": allowed,
            "timeout": 0.5 if mode == "timeout" else 3,
        }
    return json.dumps({"servers": rows}).encode()


def invoke(workspace, name, arguments=None, plan=False):
    request = ToolCall(tool=name, arguments=arguments or {})
    return workspace.registry.execute(request, plan_only=plan)


def test_discovery_namespaces_validation_and_local_plan_policy(tmp_path):
    approvals = []
    workspace = Workspace(tmp_path, lambda preview: approvals.append(preview) or False)
    services = MCPServices(lambda _: None)
    try:
        services.connect(
            load_config(
                config(
                    tmp_path,
                    alpha=("normal", ["echo"]),
                    beta=("normal", []),
                    dup=("duplicate", []),
                )
            ),
            workspace,
            False,
        )
        assert "mcp__alpha__echo" in workspace.catalog()
        assert "mcp__beta__echo" in workspace.catalog()
        assert "mcp__alpha__other" in workspace.catalog()
        assert "mcp__dup__echo" not in workspace.catalog()
        assert "mcp__beta__echo" not in workspace.catalog(plan_only=True)
        assert invoke(workspace, "mcp__alpha__echo", {"text": 5}).status == "invalid_arguments"
        assert (
            invoke(workspace, "mcp__beta__echo", {"text": "x"}, plan=True).status == "mode_blocked"
        )
        assert not approvals
        assert (
            invoke(workspace, "mcp__alpha__echo", {"text": "x"}, plan=True).status
            == "approval_denied"
        )
        assert not (tmp_path / "alpha.called").exists()
        assert len(approvals) == 1
    finally:
        services.close()
    assert all(client.process.poll() is not None for client in services.clients)


@pytest.mark.parametrize("mode,reason", [("timeout", "timed out"), ("disconnect", "disconnected")])
def test_mcp_failure_leaves_builtin_available(tmp_path, mode, reason):
    (tmp_path / "file.txt").write_text("built-in")
    workspace = Workspace(tmp_path, lambda _: True)
    services = MCPServices(lambda _: None)
    try:
        services.connect(load_config(config(tmp_path, broken=(mode, []))), workspace, False)
        result = invoke(workspace, "mcp__broken__echo", {"text": "x"})
        assert result.status == "execution_error" and reason in result.data["message"]
        assert services.clients[0].process.poll() is not None
        assert invoke(workspace, "read_file", {"path": "file.txt"}).data["lines"] == ["built-in"]
    finally:
        services.close()


def test_startup_protocol_error_and_missing_executable_are_isolated(tmp_path):
    workspace = Workspace(tmp_path, lambda _: True)
    warnings = []
    services = MCPServices(warnings.append)
    content = json.loads(config(tmp_path, bad=("bad-start", []), ok=("normal", [])))
    content["servers"]["missing"] = {"argv": [str(tmp_path / "missing-program")]}
    try:
        services.connect(load_config(json.dumps(content).encode()), workspace, False)
        assert len(warnings) == 2
        assert "mcp__bad__echo" not in workspace.catalog()
        assert invoke(workspace, "mcp__ok__echo", {"text": "works"}).data["text"] == "works"
    finally:
        services.close()


def test_cli_exits_and_closes_stdio(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    path = tmp_path / "mcp.json"
    path.write_bytes(config(tmp_path, demo=("normal", ["echo"])))
    monkeypatch.setenv("MERCURY_LLM_PROVIDER", "ollama")
    monkeypatch.setattr("mercury.cli.main.approve", lambda _: True)
    replies = iter(
        [
            json.dumps({"tool": "mcp__demo__echo", "arguments": {"text": "closed"}}),
            "Done",
        ]
    )

    def complete(self, messages):
        assert "mcp__demo__echo" in messages[0]["content"]
        if "toolResult" in messages[-1]["content"]:
            assert json.loads(messages[-1]["content"])["data"]["text"] == "closed"
        return next(replies)

    monkeypatch.setattr(ModelAdapter, "complete", complete)
    assert (
        main(
            [
                "--workspace",
                str(tmp_path),
                "--no-save",
                "--no-stream",
                "--plan",
                "--mcp-config",
                str(path),
                "Try echo.",
            ]
        )
        == 0
    )
    assert (tmp_path / "demo.called").read_text() == "echo"
    assert (tmp_path / "demo").read_text() == "stdin closed"


def test_duplicate_config_service_keys_are_rejected():
    with pytest.raises(ValueError, match="Duplicate"):
        load_config(b'{"servers":{"demo":{"argv":["one"]},"demo":{"argv":["two"]}}}')


def test_interactive_mcp_reconnect_preserves_plan_visibility(tmp_path, monkeypatch, capsys):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    path = tmp_path / "mcp.json"
    path.write_bytes(config(tmp_path, demo=("normal", ["echo"]), hidden=("normal", [])))
    monkeypatch.setenv("MERCURY_LLM_PROVIDER", "ollama")
    commands = iter(["/mcp", "/mcp reconnect", "/quit"])
    monkeypatch.setattr("builtins.input", lambda _: next(commands))
    assert (
        main(["--workspace", str(tmp_path), "--plan", "--no-save", "--mcp-config", str(path)]) == 0
    )
    output = capsys.readouterr().out
    assert output.count("demo: connected (1 tools)") == 2
    assert output.count("hidden: skipped_plan (0 tools)") == 2
    assert (tmp_path / "demo").read_text() == "stdin closed"
    assert not (tmp_path / "hidden").exists()
