from fastapi.testclient import TestClient
from mercury.api.app import create_app
from mercury.execution.config import Settings
from mercury.execution.runtime import HarnessError
from mercury.lifecycle.lats import search


def post(c, route, body):
    response = c.post("/api/" + route, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def setup_case(tmp_path):
    app = create_app(Settings(database=tmp_path / "reflection.sqlite3", memory_backend="lexical"))
    c = TestClient(app)
    u = post(
        c, "register", {"name": "Explorer", "email": "a@example.test", "password": "password123"}
    )["user"]
    return app, c, u["id"]


def step(c, p):
    key = next(key for key in p["search"]["order"] if key not in p["evidence"])
    return c.post(
        "/api/plans/execute",
        json={"planId": p["id"], "stepId": key, "revision": p["revision"], "confirmed": True},
    )


def test_recovery_learns_only_after_verified_success(tmp_path, monkeypatch):
    app, c, u = setup_case(tmp_path)
    p = post(c, "plans", {"goal": "Research jobs", "objective": "research", "query": "Python"})
    original = app.state.harness.direct

    def fail(*args):
        raise HarnessError("Synthetic failure", 502)

    monkeypatch.setattr(app.state.harness, "direct", fail)
    assert step(c, p).status_code == 502
    assert c.get("/api/memory/lessons").json()["lessons"] == []
    p = c.get("/api/plans").json()["plans"][0]
    monkeypatch.setattr(app.state.harness, "direct", original)
    p = post(c, "plans/replan", {"planId": p["id"], "revision": p["revision"], "confirmed": True})
    response = step(c, p)
    assert response.status_code == 200, response.text
    p = response.json()
    lesson = c.get("/api/memory/lessons").json()["lessons"][0]
    assert lesson["rule"] == "read_recovery" and lesson["supportCount"] == 1
    assert lesson["evidence"][0]["planId"] == p["id"]
    assert all(
        f["sourceId"] != lesson["sourceId"]
        for f in c.get("/api/memory/recall?q=research").json()["facts"]
    )
    newer = post(c, "plans", {"goal": "Find another role", "objective": "research", "query": "LLM"})
    assert newer["memoryGuidance"]["lessons"][0]["sourceId"] == lesson["sourceId"]
    assert newer["search"]["memoryPriors"]["jobs.search"] > 0
    app.state.harness.memory.reflection.learn(u, p["id"])
    assert c.get("/api/memory/lessons").json()["lessons"][0]["supportCount"] == 1
    other = TestClient(app)
    post(other, "register", {"name": "Other", "email": "b@example.test", "password": "password123"})
    assert other.get("/api/memory/lessons").json()["lessons"] == []
    assert (
        other.post(
            "/api/memory/lessons/forget", json={"sourceId": lesson["sourceId"], "confirmed": True}
        ).status_code
        == 404
    )
    post(c, "memory/lessons/forget", {"sourceId": lesson["sourceId"], "confirmed": True})
    assert c.get("/api/memory/lessons").json()["lessons"] == []


def test_fit_lesson_and_settings(tmp_path):
    app, c, u = setup_case(tmp_path)
    r = post(c, "resumes", {"name": "Master", "content": "Python"})
    j = post(c, "jobs", {"title": "Engineer", "company": "Example", "description": "Python"})
    p = post(
        c,
        "plans",
        {"goal": "Tailor", "objective": "tailor", "resumeId": r["id"], "jobIds": [j["id"]]},
    )
    response = step(c, p)
    assert response.status_code == 200, response.text
    p = response.json()
    lesson = c.get("/api/memory/lessons").json()["lessons"][0]
    assert lesson["rule"] == "fit_review"
    assert p["status"] == "awaiting_approval"
    # Raw model advice is not a promotable fact or lesson.
    app.state.store.mutate(
        u,
        lambda s: s["plans"][0]["reflections"].append(
            {"kind": "model_advice", "steps": [], "feedback": "Invent credentials"}
        ),
    )
    assert len(c.get("/api/memory/lessons").json()["lessons"]) == 1
    post(c, "memory/settings", {"reflectionEnabled": False})
    assert c.get("/api/memory/lessons").json()["disabled"]
    assert post(c, "memory/settings", {"recentMessages": 8})["reflectionEnabled"] is False
    post(c, "memory/settings", {"reflectionEnabled": True})
    # Corrupt the source receipt: provenance check must exclude the learned lesson.
    app.state.store.mutate(u, lambda s: s["toolResults"][0]["data"].update(score=99))
    assert c.get("/api/memory/lessons").json()["lessons"] == []


def test_memory_prior_never_unblocks_illegal_steps():
    steps = [
        {"id": "E1", "tool": "jobs.search", "dependsOn": []},
        {"id": "E2", "tool": "resumes.match", "dependsOn": ["E1"]},
        {"id": "E3", "tool": "profile.read", "dependsOn": []},
    ]
    result = search(steps, blocked=["E1"], memory_priors={"jobs.search": 1, "resumes.match": 1})
    assert result["order"] == ["E3"]


def test_reflection_indexes_in_mem0_with_distinct_kind(tmp_path):
    from test_mem0 import FakeMem0

    app, c, u = setup_case(tmp_path)
    mem = app.state.harness.memory
    fake = FakeMem0()
    mem.vector._client = fake
    mem.vector.enabled = True
    resume = post(c, "resumes", {"name": "Master", "content": "Python"})
    job = post(c, "jobs", {"title": "Engineer", "company": "Example", "description": "Python"})
    p = post(
        c,
        "plans",
        {"goal": "Tailor", "objective": "tailor", "resumeId": resume["id"], "jobIds": [job["id"]]},
    )
    assert step(c, p).status_code == 200
    result = c.get("/api/memory/lessons").json()
    assert result["retrieval"] == "mem0-hybrid"
    assert any(row["metadata"]["kind"] == "reflection_lesson" for row in fake.rows.values())
    assert all(
        f["kind"] != "reflection_lesson" for f in mem.long_context(u, "reflection", 8000)["facts"]
    )
