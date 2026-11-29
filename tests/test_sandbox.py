from fastapi.testclient import TestClient
from mercury.api.app import create_app
from mercury.execution.config import Settings
from mercury.execution.sandbox import isolated_match
from mercury.execution.worker import keyword_match


def post(c, path, body):
    response = c.post("/api/" + path, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def seed(tmp_path, **settings):
    app = create_app(
        Settings(database=tmp_path / "sandbox.sqlite3", memory_backend="lexical", **settings)
    )
    c = TestClient(app)
    u = post(
        c,
        "register",
        {"name": "Explorer", "email": "sandbox@example.test", "password": "password123"},
    )["user"]
    r = post(c, "resumes", {"name": "Master", "content": "Python engineer"})
    j = post(c, "jobs", {"title": "Engineer", "company": "Example", "description": "Python"})
    p = post(c, "plans", {"goal": "Prepare application", "resumeId": r["id"], "jobIds": [j["id"]]})
    return app, c, u, p


def issue(c, p):
    preview = c.get("/api/plans/" + p["id"] + "/grant-preview").json()
    return post(
        c,
        "plans/grant",
        {
            "planId": p["id"],
            "revision": p["revision"],
            "stepIds": [s["stepId"] for s in preview["eligible"]],
            "confirmed": True,
        },
    )


def run(c, p, g):
    return c.post(
        "/api/plans/run-granted",
        json={"planId": p["id"], "revision": p["revision"], "grantId": g["id"]},
    )


def test_grant_runs_local_steps_and_stops_at_human_checkpoint(tmp_path):
    app, c, u, p = seed(tmp_path)
    grant = issue(c, p)
    assert len(grant["scope"]) == 4
    assert all(s["tool"] != "human.submission" for s in grant["scope"])
    response = run(c, p, grant)
    assert response.status_code == 200, response.text
    result = response.json()
    assert len(result["executed"]) == 3
    p = result["plan"]
    assert len(p["evidence"]) == 3
    state = c.get("/api/workspace").json()
    assert len(state["applications"]) == 1 and state["applications"][0]["status"] == "Draft"
    assert run(c, p, grant).json()["executed"] == []
    next_step = next(k for k in p["search"]["order"] if k not in p["evidence"])
    post(
        c,
        "applications/status",
        {"applicationId": state["applications"][0]["id"], "status": "Submitted", "confirmed": True},
    )
    p = post(
        c,
        "plans/execute",
        {"planId": p["id"], "stepId": next_step, "revision": p["revision"], "confirmed": True},
    )
    result = run(c, p, grant).json()
    assert result["stopReason"] == "completed" and len(result["executed"]) == 1
    final = c.get("/api/workspace").json()
    assert len(final["interviews"]) == 1
    assert len(final["executionGrants"][0]["used"]) == 4
    assert any(e.get("source") == "capability" for r in final["runs"] for e in r["events"])


def test_revoke_scope_and_expiry(tmp_path):
    app, c, u, p = seed(tmp_path)
    human = next(s["id"] for s in p["steps"] if s["tool"] == "human.submission")
    body = {"planId": p["id"], "revision": p["revision"], "stepIds": [human], "confirmed": True}
    assert c.post("/api/plans/grant", json=body).status_code == 403
    grant = issue(c, p)
    other = TestClient(app)
    post(
        other,
        "register",
        {"name": "Other", "email": "other@example.test", "password": "password123"},
    )
    assert run(other, p, grant).status_code == 404
    app.state.store.mutate(
        u["id"], lambda s: s["executionGrants"][0].update(expiresAt="2000-01-01T00:00:00+00:00")
    )
    assert run(c, p, grant).status_code == 403
    grant = issue(c, p)
    post(c, "plans/revoke-grant", {"grantId": grant["id"], "confirmed": True})
    assert run(c, p, grant).status_code == 403
    grant = issue(c, p)
    post(c, "tools/policy", {"name": "resumes.match", "enabled": False})
    assert run(c, p, grant).status_code == 403


def test_replan_invalidates_grant_and_external_provider_excluded(tmp_path):
    app, c, u, p = seed(tmp_path, llm_key="test-only", job_url="https://example.test")
    preview = c.get("/api/plans/" + p["id"] + "/grant-preview").json()
    assert {s["tool"] for s in preview["eligible"]} == {"resumes.match", "applications"}
    grant = issue(c, p)
    p = post(c, "plans/replan", {"planId": p["id"], "revision": p["revision"], "confirmed": True})
    assert run(c, p, grant).status_code == 403
    research = post(c, "plans", {"goal": "Search", "objective": "research", "query": "Python"})
    assert c.get("/api/plans/" + research["id"] + "/grant-preview").json()["eligible"] == []


def test_fixed_worker_result_matches_reference():
    text = "Python, SQL, engineer"
    job = "Python engineer"
    assert isolated_match(text, job) == keyword_match(text, job)
