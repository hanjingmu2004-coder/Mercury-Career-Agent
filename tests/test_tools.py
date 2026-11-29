import httpx
from fastapi.testclient import TestClient
from mercury.api.app import create_app
from mercury.execution.runtime import Settings


def make(tmp_path):
    app = create_app(
        Settings(
            database=tmp_path / "tools.sqlite3",
            memory_backend="lexical",
            web_search_key="synthetic-test-key",
            web_search_provider="brave",
            browser_enabled=True,
        )
    )
    c = TestClient(app)
    assert (
        c.post(
            "/api/register",
            json={"name": "Explorer", "email": "a@example.test", "password": "password123"},
        ).status_code
        == 200
    )
    return app, c


def post(c, path, b):
    r = c.post("/api/" + path, json=b)
    assert r.status_code == 200, r.text
    return r.json()


def prepare(c, name, args):
    return post(c, "tools/prepare", {"name": name, "arguments": args})


def call(c, p):
    return post(c, "tools/call", {"approvalId": p["id"], "confirmed": True})["structuredContent"]


def test_catalog_policy_replay_and_isolation(tmp_path):
    app, c = make(tmp_path)
    tools = c.get("/api/tools/list").json()["tools"]
    names = {t["name"] for t in tools}
    assert {
        "web.search",
        "web.page.read",
        "web.form.prepare",
        "web.form.fill",
        "memory.recall",
        "resumes.match",
    } <= names
    assert all("inputSchema" in t and "outputSchema" in t and "annotations" in t for t in tools)
    assert (
        c.post("/api/tools/prepare", json={"name": "bad.tool", "arguments": {}}).status_code == 404
    )
    p = prepare(c, "profile.read", {})
    c2 = TestClient(app)
    post(c2, "register", {"name": "Other", "email": "b@example.test", "password": "password123"})
    assert (
        c2.post("/api/tools/call", json={"approvalId": p["id"], "confirmed": True}).status_code
        == 404
    )
    assert (
        c.post("/api/tools/call", json={"approvalId": p["id"], "confirmed": False}).status_code
        == 422
    )
    assert call(c, p)["data"]["profile"]["name"] == "Explorer"
    assert (
        c.post("/api/tools/call", json={"approvalId": p["id"], "confirmed": True}).status_code
        == 409
    )
    p = prepare(c, "profile.read", {})
    post(c, "tools/policy", {"name": "profile.read", "enabled": False})
    assert (
        c.post("/api/tools/call", json={"approvalId": p["id"], "confirmed": True}).status_code
        == 403
    )


def test_search_read_and_form_preview(tmp_path, monkeypatch):
    app, c = make(tmp_path)
    hub = app.state.toolhub
    calls = []
    real_client = httpx.Client

    def handler(req):
        calls.append((req.method, str(req.url)))
        if req.url.host == "api.search.brave.com":
            return httpx.Response(
                200,
                json={
                    "web": {
                        "results": [
                            {
                                "title": "Example job",
                                "url": "https://jobs.lever.co/example/123",
                                "description": "Python role",
                            }
                        ]
                    }
                },
            )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text="<html><title>Example</title><script>ignore this script</script><body>Python Engineer</body></html>",
        )

    import mercury.tooling.web as web

    monkeypatch.setattr(
        web.httpx,
        "Client",
        lambda *a, **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    p = prepare(c, "web.search", {"query": "Python Engineer"})
    assert calls == []
    r = call(c, p)
    assert r["data"]["results"][0]["title"] == "Example job"
    assert len(calls) == 1
    assert c.post(
        "/api/tools/prepare",
        json={"name": "web.page.read", "arguments": {"url": "https://127.0.0.1/private"}},
    ).status_code in (400, 403)
    assert (
        c.post(
            "/api/tools/prepare",
            json={"name": "web.page.read", "arguments": {"url": "https://unapproved.example/jobs"}},
        ).status_code
        == 403
    )
    r = call(c, prepare(c, "web.page.read", {"url": "https://jobs.lever.co/example/123"}))
    assert "Python Engineer" in r["data"]["text"] and "ignore this script" not in r["data"]["text"]
    resume = post(c, "resumes", {"name": "Master", "content": "Verified Python experience"})
    job = post(
        c,
        "jobs",
        {
            "title": "Engineer",
            "company": "Example",
            "description": "Python",
            "url": "https://jobs.lever.co/example/123",
        },
    )
    a = post(c, "applications", {"jobId": job["id"], "resumeId": resume["id"]})
    draft = call(
        c,
        prepare(
            c,
            "web.form.prepare",
            {
                "applicationId": a["id"],
                "fields": {"email": "applicant@example.test", "first_name": "Explorer"},
            },
        ),
    )["data"]
    assert draft["resumeId"] == resume["id"] and draft["externalSubmitted"] is False
    filled = []

    def fill(url, fields):
        filled.append((url, fields))
        return {
            "filled": ["email", "first_name"],
            "unresolved": [],
            "externalSubmitted": False,
            "mode": "offline review preview",
        }

    monkeypatch.setattr(hub.web.browser, "fill", fill)
    p = prepare(c, "web.form.fill", {"draftId": draft["id"]})
    assert p["preview"]["fields"]["email"] == "applicant@example.test"
    assert not filled
    r = call(c, p)
    assert filled and r["data"]["externalSubmitted"] is False
    assert c.get("/api/workspace").json()["applications"][0]["status"] == "Draft"
    assert (
        c.post(
            "/api/tools/prepare",
            json={
                "name": "web.form.prepare",
                "arguments": {"applicationId": a["id"], "fields": {"password": "not-allowed"}},
            },
        ).status_code
        == 422
    )


def test_agent_search_and_model_tool_discovery(tmp_path, monkeypatch):
    app, c = make(tmp_path)
    t = post(c, "threads", {})
    r = post(c, "chat", {"threadId": t["id"], "message": "Search web for Python jobs"})["reply"]
    assert r["proposal"]["action"] == "web.search" and r["route"] == "tools"
    monkeypatch.setattr(
        app.state.harness.tools.model,
        "complete",
        lambda m: '{"answer":"Review profile","tool":{"name":"profile.read","arguments":{}}}',
    )
    r = post(c, "chat", {"threadId": t["id"], "message": "Show my profile"})["reply"]
    assert r["proposal"]["action"] == "profile.read"
    p = r["proposal"]
    result = post(
        c, "agent/execute", {"threadId": t["id"], "proposalId": p["id"], "confirmed": True}
    )
    assert result["data"]["profile"]["name"] == "Explorer"
