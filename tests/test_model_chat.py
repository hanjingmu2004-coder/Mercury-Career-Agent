from fastapi.testclient import TestClient
from mercury.api.app import create_app
from mercury.execution.config import Settings
from mercury.execution.runtime import HarnessError


def setup_chat(tmp_path):
    app = create_app(
        Settings(
            database=tmp_path / "live-chat.sqlite3",
            memory_backend="lexical",
            llm_provider="ollama",
            llm_model="qwen3:8b",
        )
    )
    c = TestClient(app)
    assert (
        c.post(
            "/api/register",
            json={"name": "Explorer", "email": "live@example.test", "password": "password123"},
        ).status_code
        == 200
    )
    thread = c.post("/api/threads", json={}).json()
    return app, c, thread["id"]


def test_model_first_does_not_force_keyword_tool(tmp_path, monkeypatch):
    app, c, tid = setup_chat(tmp_path)
    calls = []

    def answer(messages):
        calls.append(messages)
        return "An interview is a conversation about your experience."

    monkeypatch.setattr(app.state.harness.tools.model, "complete", answer)
    r = c.post(
        "/api/chat",
        json={
            "threadId": tid,
            "message": "Explain how to prepare for an interview, not an action.",
        },
    )
    assert r.status_code == 200, r.text
    reply = r.json()["reply"]
    assert (
        len(calls) == 1
        and reply["content"] == "An interview is a conversation about your experience."
    )
    assert "proposal" not in reply and reply["route"] is None
    assert reply["model"] == "qwen3:8b" and reply["provider"] == "ollama"


def test_configured_model_failure_is_not_template_reply(tmp_path, monkeypatch):
    app, c, tid = setup_chat(tmp_path)

    def fail(messages):
        raise HarnessError("Model inference timed out.", 504)

    monkeypatch.setattr(app.state.harness.tools.model, "complete", fail)
    assert (
        c.post(
            "/api/chat", json={"threadId": tid, "message": "Help me with interviews"}
        ).status_code
        == 504
    )
