from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from mercury.api.app import create_app
from mercury.execution.runtime import Settings


def make_client(tmp_path):
    return TestClient(
        create_app(Settings(database=tmp_path / "test.sqlite3", memory_backend="lexical"))
    )


def register(c, email="a@example.test"):
    r = c.post(
        "/api/register",
        json={"name": "Explorer", "email": email, "password": " test-password-123 "},
    )
    assert r.status_code == 200, r.text
    return r.json()["user"]


def post(c, route, body):
    r = c.post("/api/" + route, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def seed(c):
    post(
        c,
        "profile",
        {
            "name": "Explorer",
            "target": "Python Engineer",
            "location": "Singapore",
            "skills": "Python, testing",
            "experience": "Built a Python project.",
        },
    )
    resume = post(
        c,
        "resumes",
        {"name": "Master", "content": "Python developer. Built a project with testing."},
    )
    job = post(
        c,
        "jobs",
        {
            "title": "Python Engineer",
            "company": "Example",
            "description": "Python testing project",
            "location": "Singapore",
            "url": "https://example.test/jobs",
        },
    )
    return resume, job


def test_execution_and_governance(tmp_path):
    c = make_client(tmp_path)
    assert c.get("/api/health").json()["backend"] == "FastAPI"
    assert c.get("/").status_code == 200
    assert c.get("/platform.js").status_code == 200
    assert c.get("/mercury/main.py").status_code == 404
    assert c.get("/data/mercury.sqlite3").status_code == 404
    assert c.get("/api/workspace").status_code == 401
    register(c)
    assert c.get("/api/session").json()["user"]["email"] == "a@example.test"
    assert (
        c.post("/api/profile", json={}, headers={"Origin": "https://other.test"}).status_code == 403
    )
    post(c, "logout", {})
    assert c.get("/api/workspace").status_code == 401
    assert (
        c.post(
            "/api/login", json={"email": "a@example.test", "password": "test-password-123"}
        ).status_code
        == 401
    )
    post(c, "login", {"email": "a@example.test", "password": " test-password-123 "})


def test_tools_and_snapshot(tmp_path):
    c = make_client(tmp_path)
    register(c)
    r, j = seed(c)
    master = post(c, "resumes/generate", {})
    assert "Built a Python project" in master["content"]
    found = c.get("/api/jobs/search", params={"q": "Python", "resumeId": r["id"]}).json()["results"]
    assert found[0]["match"]["score"] > 0
    v = post(c, "resumes/tailor", {"resumeId": r["id"], "jobId": j["id"]})
    assert v["parentId"] == r["id"] and v["jobId"] == j["id"]
    a = post(c, "applications", {"jobId": j["id"], "resumeId": v["id"]})
    post(c, "resumes/revise", {"resumeId": v["id"], "name": "Later", "content": "Later version"})
    assert (
        c.post(
            "/api/applications/status", json={"applicationId": a["id"], "status": "Submitted"}
        ).status_code
        == 400
    )
    post(
        c,
        "applications/status",
        {"applicationId": a["id"], "status": "Submitted", "confirmed": True},
    )
    g = post(c, "interviews", {"applicationId": a["id"]})
    assert g["resumeId"] == v["id"]
    assert "Python developer" in g["content"] and "Later version" not in g["content"]
    j2 = post(
        c, "jobs", {"title": "Other job", "company": "Example", "description": "Other requirements"}
    )
    assert (
        c.post("/api/applications", json={"jobId": j2["id"], "resumeId": v["id"]}).status_code
        == 400
    )
    c2 = TestClient(c.app)
    register(c2, "b@example.test")
    assert c2.get("/api/workspace").json()["resumes"] == []
    assert (
        c2.post(
            "/api/resumes/revise", json={"resumeId": v["id"], "name": "x", "content": "x"}
        ).status_code
        == 404
    )
    c3 = TestClient(
        create_app(Settings(database=tmp_path / "test.sqlite3", memory_backend="lexical"))
    )
    post(c3, "login", {"email": "a@example.test", "password": " test-password-123 "})
    assert c3.get("/api/workspace").json()["applications"][0]["status"] == "Submitted"


def test_lifecycle_trace_and_approval(tmp_path):
    c = make_client(tmp_path)
    register(c)
    r, j = seed(c)
    t = post(c, "threads", {})
    reply = post(c, "chat", {"threadId": t["id"], "message": "Tailor Master to Python Engineer"})[
        "reply"
    ]
    p = reply["proposal"]
    assert p["action"] == "resumes/tailor"
    before = c.get("/api/workspace").json()
    assert len(before["resumes"]) == 1
    assert before["runs"][0]["status"] == "awaiting_approval"
    assert (
        c.post(
            "/api/agent/execute",
            json={"threadId": t["id"], "proposalId": p["id"], "confirmed": False},
        ).status_code
        == 422
    )
    args = {"threadId": t["id"], "proposalId": p["id"], "confirmed": True}
    v = post(c, "agent/execute", args)
    assert v["jobId"] == j["id"]
    assert c.post("/api/agent/execute", json=args).status_code == 400
    run = c.get("/api/runs").json()["runs"][0]
    assert run["status"] == "completed" and run["steps"] == 1
    assert {
        "context.loaded",
        "approval.granted",
        "tool.started",
        "verification.passed",
        "run.completed",
    } <= {e["type"] for e in run["events"]}
    assert "Python developer" not in str(run)
    registry = c.get("/api/tools").json()["tools"]
    assert all(t["approvalRequired"] for t in registry)


def test_failure_budget_and_recovery(tmp_path, monkeypatch):
    from mercury.execution.runtime import HarnessError

    c = make_client(tmp_path)
    register(c)
    r, j = seed(c)
    t = post(c, "threads", {})
    p = post(c, "chat", {"threadId": t["id"], "message": "Tailor Master to Python Engineer"})[
        "reply"
    ]["proposal"]
    args = {"threadId": t["id"], "proposalId": p["id"], "confirmed": True}
    model = c.app.state.harness.tools.model
    original = model.complete

    def fail(messages):
        raise HarnessError("Simulation: model unavailable", 502)

    monkeypatch.setattr(model, "complete", fail)
    assert c.post("/api/agent/execute", json=args).status_code == 502
    state = c.get("/api/workspace").json()
    assert len(state["resumes"]) == 1 and state["runs"][0]["status"] == "failed"
    assert state["threads"][0]["messages"][-1]["proposal"]["state"] == "pending"
    monkeypatch.setattr(model, "complete", original)
    post(c, "agent/execute", args)
    assert c.get("/api/runs").json()["runs"][0]["steps"] == 2


def test_generation_verification_and_trace(tmp_path):
    c = make_client(tmp_path)
    register(c)
    r, j = seed(c)
    post(c, "resumes/generate", {})
    run = c.get("/api/runs").json()["runs"][0]
    assert run["tool"] == "resumes/generate" and run["status"] == "completed"
    assert any(e["type"] == "tool.completed" and "durationMs" in e for e in run["events"])


def test_sequential_workflow_checkpoint(tmp_path):
    c = make_client(tmp_path)
    register(c)
    r, j = seed(c)
    w = post(c, "workflows", {"resumeId": r["id"], "jobId": j["id"]})
    wid = w["id"]

    def args(key):
        return {"workflowId": wid, "expectedStep": key, "confirmed": True}

    for key in ("master", "job", "tailor", "draft"):
        w = post(c, "workflows/advance", args(key))
    assert c.post("/api/workflows/advance", json=args("draft")).status_code == 409
    assert c.post("/api/workflows/advance", json=args("submission")).status_code == 409
    post(
        c,
        "applications/status",
        {"applicationId": w["refs"]["applicationId"], "status": "Submitted", "confirmed": True},
    )
    post(c, "workflows/advance", args("submission"))
    w = post(c, "workflows/advance", args("guide"))
    assert w["status"] == "completed"
    state = c.get("/api/workspace").json()
    assert state["interviews"][0]["resumeId"] == w["refs"]["tailoredId"]
    assert c.post("/api/workflows/advance", json=args("guide")).status_code == 409
