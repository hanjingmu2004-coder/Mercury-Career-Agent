import json
import pytest
from fastapi.testclient import TestClient

from mercury.api.app import create_app
from mercury.execution.config import Settings
from mercury.execution.runtime import HarnessError, digest, now
from mercury.context.memory import encoded
from mercury.context.budget import TokenBudget
from mercury.tooling.career import ModelAdapter


def post(c, path, body):
    r = c.post("/api/" + path, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def setup_case(tmp_path):
    cfg = Settings(database=tmp_path / "context.sqlite3", memory_backend="lexical")
    app = create_app(cfg)
    c = TestClient(app)
    u = post(
        c,
        "register",
        {"name": "Explorer", "email": "context@example.test", "password": "password123"},
    )["user"]["id"]
    return app, c, u, cfg


def test_full_chat_compacts_and_preserves_exact_evidence(tmp_path, monkeypatch):
    app, c, u, cfg = setup_case(tmp_path)
    post(
        c,
        "profile",
        {
            "name": "Explorer",
            "target": "LLM Engineer",
            "location": "Singapore",
            "experience": "Verified internship in 2025.",
        },
    )
    post(
        c,
        "memory/settings",
        {"recentMessages": 40, "shortBudget": 30000, "midBudget": 20000, "longBudget": 30000},
    )
    thread = post(c, "threads", {})
    messages = [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"Turn {i}: " + ("历史对话内容 " * 250),
            "createdAt": now(),
        }
        for i in range(40)
    ]
    app.state.store.mutate(u, lambda s: s["threads"][0].update(messages=messages))
    captured = []
    monkeypatch.setattr(
        app.state.harness.tools.model, "complete", lambda m: captured.extend(m) or "Acknowledged"
    )
    prompt = "Only consider Singapore and do not invent credentials."
    post(c, "chat", {"threadId": thread["id"], "message": prompt})
    assert captured[-1]["content"] == prompt
    assert TokenBudget(cfg).count(captured) <= TokenBudget(cfg).limit
    assert "LLM Engineer" in str(captured)
    snapshot = c.get("/api/context/checkpoints").json()["snapshots"][0]
    assert snapshot["compacted"] and snapshot["afterTokens"] < snapshot["beforeTokens"]
    assert snapshot["checkpoint"]["skill"]["name"] == "context-compaction"
    assert snapshot["checkpoint"]["originalThreadHash"] == digest(encoded(messages))
    for ref in snapshot["checkpoint"]["historyRefs"]:
        assert digest(encoded(messages[ref["messageIndex"]])) == ref["sha256"]
    assert len(app.state.store.read(u)["threads"][0]["messages"]) == len(messages) + 2
    assert (
        c.get("/api/context/checkpoints/" + snapshot["id"] + "/history/0").json()["message"]
        == messages[0]
    )
    audit = c.get("/api/governance/hooks").json()["events"]
    assert any(e["phase"] == "PreCompact" and e["operation"] == "context.pack" for e in audit)
    assert any(e["phase"] == "PostCompact" and e["operation"] == "context.pack" for e in audit)


def test_active_plan_checkpoint_pins_evidence_and_account_scope(tmp_path, monkeypatch):
    app, c, u, cfg = setup_case(tmp_path)
    r = post(c, "resumes", {"name": "Master", "content": "Python"})
    j = post(c, "jobs", {"title": "Engineer", "company": "Example", "description": "Python"})
    t = post(c, "threads", {})
    plan_reply = post(
        c, "chat", {"threadId": t["id"], "message": "Plan: tailor my resume for Engineer"}
    )["reply"]
    p = c.get("/api/plans").json()["plans"][0]
    p = post(
        c,
        "plans/execute",
        {"planId": p["id"], "stepId": "E1", "revision": p["revision"], "confirmed": True},
    )
    monkeypatch.setattr(app.state.harness.tools.model, "complete", lambda m: "Review evidence")
    post(c, "chat", {"threadId": t["id"], "message": "Continue considering the plan"})
    checkpoint = c.get("/api/context/checkpoints").json()["snapshots"][0]["checkpoint"]
    assert checkpoint["plans"][0]["id"] == plan_reply["planId"]
    assert checkpoint["plans"][0]["goal"] == p["goal"]
    receipt = checkpoint["plans"][0]["evidence"]["E1"]["resultId"]
    assert c.get("/api/context/evidence/" + receipt).status_code == 200
    other = TestClient(app)
    post(
        other,
        "register",
        {"name": "Other", "email": "other@example.test", "password": "password123"},
    )
    assert other.get("/api/context/checkpoints").json()["snapshots"] == []
    assert other.get("/api/context/evidence/" + receipt).status_code == 404


def test_model_budget_fails_closed_before_provider(monkeypatch):
    cfg = Settings(llm_key="synthetic", context_window=4096, output_tokens=512, context_margin=256)
    adapter = ModelAdapter(cfg)

    def forbidden(*args, **kwargs):
        raise AssertionError("Provider must not be called for oversized required input")

    monkeypatch.setattr("mercury.tooling.career.httpx.Client", forbidden)
    with pytest.raises(HarnessError) as error:
        adapter.complete(
            [
                {"role": "system", "content": "Never omit verified facts."},
                {"role": "user", "content": "X" * 8000},
            ]
        )
    assert error.value.status == 413


def test_explicit_local_tokenizer(tmp_path):
    tokenizers = pytest.importorskip("tokenizers")
    tokenizer = tokenizers.Tokenizer(
        tokenizers.models.WordLevel({"[UNK]": 0, "Python": 1}, unk_token="[UNK]")
    )
    tokenizer.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    path = tmp_path / "tokenizer.json"
    tokenizer.save(str(path))
    budget = TokenBudget(Settings(context_tokenizer_path=str(path)))
    assert budget.method == "local-tokenizer" and budget.counter("Python Python") == 2
