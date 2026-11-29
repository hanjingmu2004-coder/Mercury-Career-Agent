import json
from fastapi.testclient import TestClient
from mercury.api.app import create_app
from mercury.execution.runtime import Settings, digest, uid, now
from mercury.context.memory import MemoryService, encoded


def client(tmp_path):
    c = TestClient(
        create_app(Settings(database=tmp_path / "memory.sqlite3", memory_backend="lexical"))
    )
    r = c.post(
        "/api/register",
        json={"name": "Explorer", "email": "memory@example.test", "password": "password-123"},
    )
    assert r.status_code == 200
    return c, r.json()["user"]["id"]


def post(c, path, b):
    r = c.post("/api/" + path, json=b)
    assert r.status_code == 200, r.text
    return r.json()


def test_long_term_version_provenance_budget_isolation(tmp_path):
    c, u = client(tmp_path)
    post(
        c,
        "profile",
        {
            "name": "Explorer",
            "target": "LLM Engineer",
            "skills": "Python, LangChain",
            "experience": "Reduced latency by 15% in 2025. NUS graduation October 2027.",
        },
    )
    note = post(
        c,
        "memory/notes",
        {
            "label": "Availability",
            "text": "Available March–October 2027 in Singapore.",
            "confirmed": True,
        },
    )
    assert (
        c.post(
            "/api/memory/notes", json={"label": "x", "text": "x", "confirmed": False}
        ).status_code
        == 422
    )
    recall = c.get("/api/memory/recall", params={"q": "Singapore availability"}).json()
    assert any(x["sourceId"] == note["id"] for x in recall["facts"])
    for f in recall["facts"]:
        raw = c.get("/api/memory/source/" + f["sourceId"]).json()
        assert raw["raw"][f["start"] : f["end"]] == f["text"]
        assert digest(f["text"]) == f["sha256"]
        assert digest(raw["raw"]) == f["sourceHash"]
    revised = post(
        c,
        "memory/revise",
        {"sourceId": note["id"], "text": "Available April–September 2027.", "confirmed": True},
    )
    assert revised["revision"] == 2
    recall = c.get("/api/memory/recall", params={"q": "availability"}).json()
    assert note["id"] not in {x["sourceId"] for x in recall["facts"]}
    assert revised["id"] in {x["sourceId"] for x in recall["facts"]}
    assert c.get("/api/memory/source/" + note["id"]).json()["raw"].startswith("Available March")
    post(c, "memory/forget", {"sourceId": revised["id"], "confirmed": True})
    assert revised["id"] not in {x["sourceId"] for x in c.get("/api/memory/recall").json()["facts"]}
    for i in range(8):
        post(
            c,
            "memory/notes",
            {
                "label": f"Project {i}",
                "text": ("Python test performance " + str(i) + "; ") * 40,
                "confirmed": True,
            },
        )
    post(c, "memory/settings", {"longBudget": 1500})
    r = c.get("/api/memory/recall", params={"q": "Python"}).json()
    assert len(encoded(r)) <= 1500 and r["omittedChunks"] > 0 and r["facts"]
    assert len(c.get("/api/memory/source/" + r["facts"][0]["sourceId"]).json()["raw"]) >= len(
        r["facts"][0]["text"]
    )
    c2 = TestClient(c.app)
    post(
        c2, "register", {"name": "Other", "email": "other@example.test", "password": "password-123"}
    )
    assert c2.get("/api/memory/source/" + note["id"]).status_code == 404
    assert all(x["sourceId"] != note["id"] for x in c2.get("/api/memory/recall").json()["facts"])


def test_context_compression_and_recall_flags(tmp_path, monkeypatch):
    c, u = client(tmp_path)
    store = c.app.state.store
    memory = c.app.state.harness.memory
    post(
        c,
        "profile",
        {
            "name": "Explorer",
            "target": "Agent Engineer",
            "experience": "Verified internship in July 2025.",
        },
    )
    thread = post(c, "threads", {})
    messages = []
    for i in range(20):
        messages.extend(
            [
                {
                    "role": "user",
                    "content": f"Conversation item {i}, interest in Python.",
                    "createdAt": now(),
                },
                {
                    "role": "assistant",
                    "content": f"Unverified assistant claim {i}: fictional employer.",
                    "createdAt": now(),
                },
            ]
        )
    store.mutate(u, lambda s: s["threads"][0].update(messages=messages))
    state = store.read(u)
    thread = state["threads"][0]
    ctx = memory.context(u, state, thread, "Python")
    assert len(ctx["shortTerm"]) <= 12
    assert ctx["midTerm"]["archive"]
    assert all(e["role"] == "user" for e in ctx["midTerm"]["archive"])
    assert "fictional employer" not in str(ctx["longTerm"])
    assert memory.inventory(u)["checkpointCount"] > 0
    for e in ctx["midTerm"]["archive"]:
        assert messages[e["messageIndex"]]["content"][e["start"] : e["end"]] == e["text"]
    n = memory.inventory(u)["checkpointCount"]
    memory.context(u, state, thread, "Python")
    assert memory.inventory(u)["checkpointCount"] == n
    captured = []
    monkeypatch.setattr(
        c.app.state.harness.tools.model, "complete", lambda m: captured.extend(m) or "Test response"
    )
    post(c, "chat", {"threadId": thread["id"], "message": "Help me with Python"})
    assert "Verified internship" in str(captured)
    assert "sourceId" in str(captured)
    post(c, "memory/settings", {"shortEnabled": False, "midEnabled": False, "longEnabled": False})
    state = store.read(u)
    ctx = memory.context(u, state, state["threads"][0], "Python")
    assert (
        ctx["shortTerm"] == [] and not any(ctx["midTerm"].values()) and ctx["longTerm"]["disabled"]
    )
    assert c.get("/api/memory/recall").json()["disabled"]
    assert memory.inventory(u)["sources"]  # disabled recall does not delete data


def test_profile_revision_and_integrity(tmp_path):
    c, u = client(tmp_path)
    post(c, "profile", {"name": "Explorer", "target": "Old target"})
    first = next(s for s in c.get("/api/memory").json()["sources"] if s["label"] == "target")
    post(c, "profile", {"name": "Explorer", "target": "New target"})
    facts = c.get("/api/memory/recall").json()["facts"]
    assert "Old target" not in str(facts) and "New target" in str(facts)
    assert c.get("/api/memory/source/" + first["id"]).json()["active"] == 0
    note = post(
        c, "memory/notes", {"label": "Integrity", "text": "Original fact", "confirmed": True}
    )
    with c.app.state.store.connect() as db:
        db.execute(
            "UPDATE memory_chunks SET text=? WHERE source_id=?", ("Fabricated fact", note["id"])
        )
    assert "Fabricated fact" not in str(c.get("/api/memory/recall").json())
