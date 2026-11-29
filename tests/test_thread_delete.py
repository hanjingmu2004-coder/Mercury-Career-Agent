from fastapi.testclient import TestClient
from mercury.api.app import create_app
from mercury.execution.config import Settings


def test_delete_owned_thread_only(tmp_path):
    app = create_app(
        Settings(
            database=tmp_path / "chat.sqlite3", memory_backend="lexical", llm_provider="template"
        )
    )
    client = TestClient(app)
    other = TestClient(app)
    for c, email in ((client, "a@example.test"), (other, "b@example.test")):
        assert (
            c.post(
                "/api/register",
                json={"name": "Explorer", "email": email, "password": "password123"},
            ).status_code
            == 200
        )
    thread = client.post("/api/threads", json={}).json()["id"]
    keep = client.post("/api/threads", json={}).json()["id"]
    assert (
        client.post("/api/chat", json={"threadId": thread, "message": "Hello"}).status_code == 200
    )
    body = {"threadId": thread, "confirmed": True}
    assert other.post("/api/threads/delete", json=body).status_code == 404
    assert client.post("/api/threads/delete", json={**body, "confirmed": False}).status_code == 422
    assert client.post("/api/threads/delete", json=body).status_code == 200
    assert [t["id"] for t in client.get("/api/workspace").json()["threads"]] == [keep]
    assert client.get("/api/context/checkpoints").json()["snapshots"] == []
    assert client.post("/api/threads/delete", json=body).status_code == 404
