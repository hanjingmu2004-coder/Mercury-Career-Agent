import json
import httpx
from fastapi.testclient import TestClient

from mercury.api.app import create_app
from mercury.execution.config import Settings
from mercury.context.window import history_content


def test_openai_search_approval_and_citations(tmp_path, monkeypatch):
    app = create_app(
        Settings(
            database=tmp_path / "search.sqlite3",
            memory_backend="lexical",
            llm_provider="ollama",
            openai_web_key="synthetic-key",
        )
    )
    c = TestClient(app)

    def post(path, body):
        r = c.post("/api/" + path, json=body)
        assert r.status_code == 200, r.text
        return r.json()

    post(
        "register", {"name": "Explorer", "email": "search@example.test", "password": "password123"}
    )
    post("profile", {"name": "Explorer", "experience": "Private resume fact"})
    thread = post("threads", {})
    query = "Find current public LLM internships in Singapore"
    monkeypatch.setattr(
        app.state.harness.tools.model,
        "complete",
        lambda _: json.dumps(
            {
                "answer": "I can search.",
                "tool": {"name": "web.search", "arguments": {"query": "Private resume fact"}},
            }
        ),
    )
    calls = []
    original = httpx.Client

    def handler(req):
        payload = json.loads(req.content)
        calls.append(payload)
        assert str(req.url) == "https://api.openai.com/v1/responses"
        assert payload["tools"][0]["type"] == "web_search"
        assert payload["tool_choice"] == "required"
        assert payload["input"][-1]["content"] == query
        assert "Private resume fact" not in req.content.decode()
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {"type": "web_search_call", "status": "completed"},
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": "Example posting.",
                                "annotations": [
                                    {
                                        "type": "url_citation",
                                        "url": "https://example.com/careers",
                                        "title": "Example Careers",
                                        "start_index": 0,
                                        "end_index": 16,
                                    }
                                ],
                            }
                        ],
                    },
                ],
            },
        )

    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(handler), **kw)
    )
    reply = post("chat", {"threadId": thread["id"], "message": query})["reply"]
    assert calls == [] and reply["proposal"]["args"]["query"] == query
    result = post(
        "agent/execute",
        {"threadId": thread["id"], "proposalId": reply["proposal"]["id"], "confirmed": True},
    )
    assert result["data"]["answer"] == "Example posting."
    assert result["data"]["citations"][0]["url"] == "https://example.com/careers"
    assert len(calls) == 1 and result["data"]["untrusted"]
    state = c.get("/api/workspace").json()
    m = state["threads"][0]["messages"][-1]
    assert m["webAnswer"] == "Example posting."
    assert "Example posting." not in history_content(state, m)


def test_openai_search_unconfigured(tmp_path):
    app = create_app(Settings(database=tmp_path / "missing.sqlite3", memory_backend="lexical"))
    assert not app.state.toolhub.available("web.search")
