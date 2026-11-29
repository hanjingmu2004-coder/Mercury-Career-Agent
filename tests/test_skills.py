import shutil
from fastapi.testclient import TestClient
from mercury.api.app import create_app
from mercury.execution.config import Settings
from mercury.skills.registry import SkillRegistry, ROOT


def post(c, route, body):
    r = c.post("/api/" + route, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def setup_case(tmp_path):
    app = create_app(Settings(database=tmp_path / "skills.sqlite3", memory_backend="lexical"))
    c = TestClient(app)
    post(
        c,
        "register",
        {"name": "Explorer", "email": "skills@example.test", "password": "password123"},
    )
    r = post(c, "resumes", {"name": "Master", "content": "Python"})
    j = post(c, "jobs", {"title": "Engineer", "company": "Example", "description": "Python"})
    return app, c, r, j


def test_discovery_progressive_loading_and_resource_scope(tmp_path, monkeypatch):
    app, c, r, j = setup_case(tmp_path)
    original = app.state.skills.load

    def forbidden(*args):
        raise AssertionError("Discovery must not load skill bodies")

    monkeypatch.setattr(app.state.skills, "load", forbidden)
    catalog = c.get("/api/skills").json()["skills"]
    assert len(catalog) == 7
    assert all("instructions" not in x and "recipe" not in x for x in catalog)
    monkeypatch.setattr(app.state.skills, "load", original)
    detail = c.get("/api/skills/resume-master").json()
    assert detail["recipe"]["tools"] == ["resumes/generate"]
    assert (
        c.get(
            "/api/skills/resume-master/resource", params={"path": "assets/resume-outline.md"}
        ).status_code
        == 200
    )
    assert (
        c.get(
            "/api/skills/resume-master/resource", params={"path": "../execution/config.py"}
        ).status_code
        == 404
    )


def test_composition_and_policy_invalidate_capability(tmp_path):
    app, c, r, j = setup_case(tmp_path)
    p = post(
        c,
        "plans",
        {"goal": "Tailor", "objective": "tailor", "resumeId": r["id"], "jobIds": [j["id"]]},
    )
    assert [s["name"] for s in p["skills"]] == ["resume-fit", "resume-tailoring"]
    assert p["steps"][1]["dependsOn"] == [p["steps"][0]["id"]]
    assert p["steps"][1]["skill"]["digest"]
    g = post(
        c,
        "plans/grant",
        {"planId": p["id"], "revision": p["revision"], "stepIds": ["E1", "E2"], "confirmed": True},
    )
    post(c, "skills/policy", {"name": "resume-fit", "enabled": False})
    assert (
        c.post(
            "/api/plans/run-granted",
            json={"planId": p["id"], "revision": p["revision"], "grantId": g["id"]},
        ).status_code
        == 403
    )
    assert (
        c.post(
            "/api/plans/execute",
            json={"planId": p["id"], "revision": p["revision"], "stepId": "E1", "confirmed": True},
        ).status_code
        == 403
    )
    assert (
        c.post(
            "/api/plans",
            json={
                "goal": "Tailor",
                "objective": "tailor",
                "resumeId": r["id"],
                "jobIds": [j["id"]],
            },
        ).status_code
        == 403
    )
    other = TestClient(app)
    post(
        other,
        "register",
        {"name": "Other", "email": "other@example.test", "password": "password123"},
    )
    assert next(s for s in other.get("/api/skills").json()["skills"] if s["name"] == "resume-fit")[
        "enabled"
    ]


def test_changed_skill_digest_blocks_existing_plan(tmp_path):
    app, c, r, j = setup_case(tmp_path)
    local = tmp_path / "bundles"
    shutil.copytree(ROOT, local)
    app.state.harness.skills = SkillRegistry(app.state.store, app.state.toolhub, local)
    p = post(
        c,
        "plans",
        {"goal": "Tailor", "objective": "tailor", "resumeId": r["id"], "jobIds": [j["id"]]},
    )
    skill = local / "resume-fit" / "SKILL.md"
    skill.write_text(
        skill.read_text(encoding="utf-8") + "\nUpdated trusted instructions.\n", encoding="utf-8"
    )
    assert (
        c.post(
            "/api/plans/execute",
            json={"planId": p["id"], "revision": p["revision"], "stepId": "E1", "confirmed": True},
        ).status_code
        == 409
    )


def test_web_skill_never_grants_network_permission(tmp_path):
    app, c, r, j = setup_case(tmp_path)
    p = post(
        c, "plans", {"goal": "Research", "objective": "web_research", "query": "Python careers"}
    )
    assert p["steps"][0]["tool"] == "web.search" and p["status"] == "blocked"
    assert c.get("/api/plans/" + p["id"] + "/grant-preview").json()["eligible"] == []
