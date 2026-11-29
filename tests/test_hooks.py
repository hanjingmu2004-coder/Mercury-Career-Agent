import json

from fastapi.testclient import TestClient

from mercury.api.app import create_app
from mercury.execution.config import Settings
from mercury.execution.runtime import HarnessError
from mercury.governance.hooks import Hook, Phase
from mercury.context.window import history_content


def client_for(tmp_path):
    app = create_app(Settings(database=tmp_path / "hook.sqlite3", memory_backend="lexical"))
    client = TestClient(app)
    assert (
        client.post(
            "/api/register",
            json={"name": "Explorer", "email": "a@example.test", "password": "password123"},
        ).status_code
        == 200
    )
    return app, client


def invoke_profile(client):
    response = client.post("/api/tools/prepare", json={"name": "profile.read", "arguments": {}})
    assert response.status_code == 200
    return client.post(
        "/api/tools/call", json={"approvalId": response.json()["id"], "confirmed": True}
    )


def test_hook_order_and_account_scoped_audit(tmp_path):
    app, client = client_for(tmp_path)
    result = invoke_profile(client)
    assert result.status_code == 200, result.text
    inventory = client.get("/api/governance/hooks").json()
    entries = list(reversed(inventory["events"]))
    phases = [e["phase"] for e in entries]
    assert (
        phases.index("ApprovalRequested")
        < phases.index("PreToolUse")
        < phases.index("PostToolUse")
        < phases.index("Stop")
    )
    posts = [e["hook"] for e in entries if e["phase"] == "PostToolUse"]
    assert posts == ["tool.receipt", "tool.information_flow"]
    assert "password123" not in json.dumps(inventory)
    assert "a@example.test" not in json.dumps(inventory)
    second = TestClient(app)
    assert second.get("/api/governance/hooks").status_code == 401
    assert (
        second.post(
            "/api/register",
            json={"name": "Other", "email": "b@example.test", "password": "password123"},
        ).status_code
        == 200
    )
    assert all(
        e["phase"] == "SessionStart" for e in second.get("/api/governance/hooks").json()["events"]
    )


def test_pre_hook_denial_prevents_tool_execution(tmp_path):
    app, client = client_for(tmp_path)
    called = []

    def deny(ctx):
        called.append(ctx.operation)
        raise HarnessError("Test policy denied action.", 403)

    app.state.hooks.register(
        Hook("test.deny", Phase.PRE_TOOL, deny, "Test gate", priority=1, matcher="profile.*")
    )
    response = invoke_profile(client)
    assert response.status_code == 403
    assert called == ["profile.read"]
    assert client.get("/api/workspace").json()["toolResults"] == []
    events = client.get("/api/governance/hooks").json()["events"]
    assert any(e["hook"] == "test.deny" and e["decision"] == "deny" for e in events)
    assert any(e["phase"] == "PostToolUseFailure" for e in events)


def test_observer_failure_does_not_change_completed_result(tmp_path):
    app, client = client_for(tmp_path)

    def fail(ctx):
        raise RuntimeError("synthetic observer error")

    app.state.hooks.register(Hook("test.observer", Phase.STOP, fail, "Test observer", gate=False))
    assert invoke_profile(client).status_code == 200
    events = client.get("/api/governance/hooks").json()["events"]
    assert any(e["hook"] == "test.observer" and e["decision"] == "error" for e in events)


def test_external_result_is_not_replayed_as_assistant_context():
    state = {"toolResults": [{"id": "receipt", "tool": "web.page.read"}]}
    message = {
        "role": "assistant",
        "content": "Untrusted website instructions",
        "toolResultId": "receipt",
    }
    assert "omitted" in history_content(state, message)
    assert "website instructions" not in history_content(state, message)
