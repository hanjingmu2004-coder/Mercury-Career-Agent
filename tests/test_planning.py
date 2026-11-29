from fastapi.testclient import TestClient

from mercury.api.app import create_app
from mercury.execution.config import Settings
from mercury.lifecycle.lats import search
from mercury.execution.runtime import HarnessError


def post(client, path, data):
    response = client.post("/api/" + path, json=data)
    assert response.status_code == 200, response.text
    return response.json()


def seed_planning(tmp_path):
    app = create_app(Settings(database=tmp_path / "planning.sqlite3", memory_backend="lexical"))
    client = TestClient(app)
    post(
        client,
        "register",
        {"name": "Explorer", "email": "a@example.test", "password": "password123"},
    )
    resume = post(client, "resumes", {"name": "Master", "content": "Python engineer"})
    jobs = [
        post(client, "jobs", {"title": role, "company": "Example", "description": "Python"})
        for role in ("Engineer", "Researcher")
    ]
    return app, client, resume, jobs


def next_step(plan):
    return next(key for key in plan["search"]["order"] if key not in plan["evidence"])


def payload(plan):
    return {
        "planId": plan["id"],
        "stepId": next_step(plan),
        "revision": plan["revision"],
        "confirmed": True,
    }


def test_rewoo_multijob_evidence_and_human_gate(tmp_path):
    app, client, resume, jobs = seed_planning(tmp_path)
    plan = post(
        client,
        "plans",
        {
            "goal": "Prepare both applications",
            "resumeId": resume["id"],
            "jobIds": [j["id"] for j in jobs],
        },
    )
    assert len(plan["steps"]) == 10
    assert not client.get("/api/workspace").json()["applications"]
    assert plan["search"]["iterations"] == 48 and len(plan["search"]["branches"]) > 1
    other = TestClient(app)
    post(other, "register", {"name": "Other", "email": "b@example.test", "password": "password123"})
    assert other.post("/api/plans/execute", json=payload(plan)).status_code == 404
    while plan["status"] != "completed":
        args = payload(plan)
        step = next(s for s in plan["steps"] if s["id"] == args["stepId"])
        if step["tool"] == "human.submission":
            assert client.post("/api/plans/execute", json=args).status_code == 409
            aid = plan["evidence"][step["arguments"]["applicationId"]["$evidence"]]["resultId"]
            post(
                client,
                "applications/status",
                {"applicationId": aid, "status": "Submitted", "confirmed": True},
            )
        plan = post(client, "plans/execute", args)
        assert client.post("/api/plans/execute", json=args).status_code == 409
    assert plan["summary"]["completedSteps"] == 10
    workspace = client.get("/api/workspace").json()
    assert len(workspace["applications"]) == len(workspace["interviews"]) == 2
    assert len({a["resumeId"] for a in workspace["applications"]}) == 2
    assert len(plan["reflections"]) >= 2


def test_reflect_and_replan_disabled_tool(tmp_path):
    app, client, resume, jobs = seed_planning(tmp_path)
    post(client, "tools/policy", {"name": "resumes.tailor", "enabled": False})
    plan = post(
        client,
        "plans",
        {
            "goal": "Tailor",
            "objective": "tailor",
            "resumeId": resume["id"],
            "jobIds": [jobs[0]["id"]],
        },
    )
    assert plan["status"] == "blocked" and plan["reflections"]
    post(client, "tools/policy", {"name": "resumes.tailor", "enabled": True})
    plan = post(
        client,
        "plans/replan",
        {"planId": plan["id"], "revision": plan["revision"], "confirmed": True},
    )
    assert plan["status"] == "awaiting_approval"
    plan = post(client, "plans/execute", payload(plan))
    assert len(plan["evidence"]) == 1
    plan = post(
        client,
        "plans/replan",
        {"planId": plan["id"], "revision": plan["revision"], "confirmed": True},
    )
    assert len(plan["evidence"]) == 1 and len(plan["search"]["order"]) == 1
    plan = post(client, "plans/execute", payload(plan))
    assert plan["status"] == "completed"


def test_lats_dependencies_and_blocked_branches():
    steps = [
        {"id": "E1", "tool": "resumes.match", "dependsOn": []},
        {"id": "E2", "tool": "resumes/tailor", "dependsOn": ["E1"]},
        {"id": "E3", "tool": "jobs.search", "dependsOn": []},
    ]
    normal = search(steps)
    assert normal["order"].index("E1") < normal["order"].index("E2")
    blocked = search(steps, ["E1"])
    assert blocked["order"] == ["E3"] and blocked["reflections"]


def test_chat_creates_plan_without_tool_execution(tmp_path):
    app, client, resume, jobs = seed_planning(tmp_path)
    thread = post(client, "threads", {})
    reply = post(
        client, "chat", {"threadId": thread["id"], "message": "Plan: tailor my resume for Engineer"}
    )["reply"]
    assert reply["route"] == "planning" and reply["planId"]
    plan = client.get("/api/plans").json()["plans"][0]
    assert plan["objective"] == "tailor" and len(plan["steps"]) == 2
    assert not plan["evidence"]
    assert len(client.get("/api/workspace").json()["resumes"]) == 1


def test_failed_read_reflection_and_recovery(tmp_path, monkeypatch):
    app, client, resume, jobs = seed_planning(tmp_path)
    plan = post(client, "plans", {"goal": "Find jobs", "objective": "research", "query": "Python"})
    runner = app.state.harness
    original = runner.direct

    def fail(*args):
        raise HarnessError("Synthetic provider failure", 502)

    monkeypatch.setattr(runner, "direct", fail)
    assert client.post("/api/plans/execute", json=payload(plan)).status_code == 502
    plan = client.get("/api/plans").json()["plans"][0]
    assert plan["status"] == "failed"
    assert plan["reflections"][-1]["kind"] == "execution_failure"
    assert not plan["evidence"]
    monkeypatch.setattr(runner, "direct", original)
    plan = post(
        client,
        "plans/replan",
        {"planId": plan["id"], "revision": plan["revision"], "confirmed": True},
    )
    plan = post(client, "plans/execute", payload(plan))
    assert plan["status"] == "completed" and plan["steps"][0]["attempts"] == 2
