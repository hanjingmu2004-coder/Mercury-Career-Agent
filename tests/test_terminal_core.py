import json
import os
import sqlite3
import subprocess

import httpx
import pytest

from mercury.cli.main import main
from mercury.cli.ink_input import DraftTask, InkInput, SpecTask
from mercury.context.budget import TokenBudget
from mercury.context.compaction import fit_context, tool_evidence
from mercury.execution.config import Settings
from mercury.execution.runtime import HarnessError
from mercury.services.sessions.store import Sessions
from mercury.services.models.adapter import ModelAdapter


def test_ink_transport_preserves_multiline_desktop_input():
    read_fd, write_fd = os.pipe()
    transport = InkInput(read_fd)
    os.close(read_fd)
    message = "Explain this code:\n  print('Mercury')\n"
    try:
        os.write(write_fd, ("\x1etask:" + json.dumps(message) + "\n").encode("utf-8"))
        os.write(write_fd, ("\x1edraft:" + json.dumps(message) + "\n").encode("utf-8"))
        os.write(write_fd, ("\x1espec:" + json.dumps(message) + "\n").encode("utf-8"))
    finally:
        os.close(write_fd)
    assert transport.read() == message
    draft = transport.read()
    assert isinstance(draft, DraftTask) and draft == message
    spec = transport.read()
    assert isinstance(spec, SpecTask) and spec == message


def test_session_resume_is_scoped_and_revisions_prevent_lost_updates(tmp_path):
    database = tmp_path / "sessions.db"
    first = Sessions(database, tmp_path / "first")
    second = Sessions(database, tmp_path / "second")
    history = [[{"role": "user", "content": "one"}, {"role": "assistant", "content": "two"}]]
    tasks = [{"title": "Inspect repository", "status": "done"}]
    session_id, revision = first.save(None, 0, history, plan=True, tasks=tasks)
    assert first.list()[0][0] == session_id
    assert first.load("latest") == (session_id, revision, history, True, tasks)
    with pytest.raises(ValueError, match="No matching"):
        second.load(session_id)
    first.save(session_id, revision, history * 2)
    with pytest.raises(ValueError, match="changed elsewhere"):
        first.save(session_id, revision, [])
    assert first.load(session_id)[2] == history * 2


def test_legacy_and_interrupted_sessions_preserve_original_transcript(tmp_path):
    database = tmp_path / "sessions.db"
    store = Sessions(database, tmp_path)
    history = [[{"role": "user", "content": "Preserve the public API."}]]
    legacy_id, _ = store.save(None, 0, history)
    with sqlite3.connect(database) as db:
        db.execute("UPDATE sessions SET history = ? WHERE id = ?", (json.dumps(history), legacy_id))
    assert store.load(legacy_id)[2:] == (history, False, [])

    messages = [
        {"role": "user", "content": "Run the tests"},
        {
            "role": "assistant",
            "content": json.dumps(
                {"tool": "run_command", "arguments": {"argv": ["python", "-m", "pytest"]}}
            ),
        },
    ]
    for executing, expected in [(False, "requested_only"), (True, "outcome_unknown")]:
        session_id, _ = store.save(
            None, 0, history, plan=True, pending={"messages": messages, "executing": executing}
        )
        original = store.read(session_id)[2]
        assert original["pending"]["messages"] == messages
        recovered = store.load(session_id)[2]
        assert list(tool_evidence(recovered[-1]))[0][1]["state"] == expected
        assert store.load(session_id)[3] is True
        assert store.read(session_id)[2] == original


def test_cli_resume_preserves_plan_mode_unless_explicitly_changed(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    database = tmp_path / "sessions.db"
    monkeypatch.setenv("MERCURY_SESSION_DB", str(database))
    monkeypatch.setenv("MERCURY_LLM_PROVIDER", "ollama")
    prompts = []

    def complete(self, messages, on_delta=None):
        prompts.append(messages[0]["content"])
        return "Finished."

    monkeypatch.setattr(ModelAdapter, "complete", complete)
    args = ["--workspace", str(tmp_path), "--no-stream"]
    assert main([*args, "--plan", "Inspect"]) == 0
    assert main([*args, "--resume", "latest", "Review"]) == 0
    assert main([*args, "--resume", "latest", "--act", "Implement"]) == 0
    assert ['"run_command"' in prompt for prompt in prompts] == [False, False, True]


def test_cli_worktree_uses_head_and_loads_explicit_skill(tmp_path, monkeypatch):
    root = tmp_path / "main"
    target = tmp_path / "isolated"
    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
    (root / "app.py").write_bytes(b"version = 1\n")
    subprocess.run(["git", "add", "app.py"], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "-m",
            "initial",
        ],
        cwd=root,
        check=True,
    )
    (root / "app.py").write_bytes(b"version = 2\n")
    skill = tmp_path / "SKILL.md"
    skill.write_text("Inspect the workspace first.", encoding="utf-8")
    monkeypatch.setenv("MERCURY_LLM_PROVIDER", "ollama")

    def complete(self, messages, on_delta=None):
        assert any("Inspect the workspace first." in message["content"] for message in messages)
        return "Ready."

    monkeypatch.setattr(ModelAdapter, "complete", complete)
    assert (
        main(
            [
                "--workspace",
                str(root),
                "--worktree",
                str(target),
                "--skill",
                str(skill),
                "--no-save",
                "--plan",
                "Review",
            ]
        )
        == 0
    )
    assert b"version = 1" in (target / "app.py").read_bytes()
    assert (root / "app.py").read_bytes() == b"version = 2\n"


def test_compaction_keeps_task_and_edit_receipts_without_mutating_transcript():
    budget = TokenBudget(Settings(context_window=2048, output_tokens=256, context_margin=128))
    task = {"role": "user", "content": "fix the tests"}
    action = {
        "role": "assistant",
        "content": json.dumps({"tool": "edit_file", "arguments": {"path": "app.py"}}),
    }
    receipt = {
        "role": "user",
        "content": json.dumps({"toolResult": "edit_file", "data": {"status": "written"}}),
    }
    current = [task, action, receipt, action, {**receipt, "content": "z" * 1400}]
    messages = fit_context(budget, [], [], current, [])
    assert task in messages
    assert "written" in messages[0]["content"]
    assert len(current) == 5 and current[2] == receipt
    assert budget.count(messages) <= budget.limit


@pytest.mark.parametrize("ollama", [False, True])
def test_streaming_delivers_text_and_closes_on_completion(monkeypatch, ollama):
    original = httpx.Client

    def respond(request):
        assert json.loads(request.content)["stream"] is True
        if ollama:
            return httpx.Response(
                200,
                headers={"content-type": "application/x-ndjson"},
                text=(
                    '{"message":{"content":"Hel"},"done":false}\n'
                    '{"message":{"content":"lo"},"done":true}\n'
                ),
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=(
                'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
                'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n'
                "data: [DONE]\n\n"
            ),
        )

    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs)
    )
    settings = Settings(llm_provider="ollama" if ollama else "compatible", llm_key="test")
    received = []
    assert ModelAdapter(settings).complete([], on_delta=received.append) == "Hello"
    assert received == ["Hel", "lo"]


def test_interrupted_stream_rejects_partial_model_output(monkeypatch):
    original = httpx.Client
    transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text='data: {"choices":[{"delta":{"content":"partial"}}]}\n\n',
        )
    )
    monkeypatch.setattr(httpx, "Client", lambda **kw: original(transport=transport, **kw))
    with pytest.raises(HarnessError, match="ended before completion"):
        ModelAdapter(Settings(llm_key="test")).complete([], on_delta=lambda delta: None)


def test_interactive_mode_switch_audits_decisions_and_persists_mode(tmp_path, monkeypatch, capsys):
    from unittest.mock import Mock
    import mercury.cli.main as cli

    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    monkeypatch.setenv("MERCURY_SESSION_DB", str(tmp_path / "sessions.db"))
    monkeypatch.setenv("MERCURY_LLM_PROVIDER", "ollama")
    audit = tmp_path / "audit.jsonl"
    approvals = Mock(side_effect=[True, False, True])
    monkeypatch.setattr(cli, "approve", approvals)
    prompts = iter(
        [
            "/help",
            "blocked",
            "/mode act",
            "denied",
            "approved",
            "/mode plan",
            "/sessions",
            "/resume latest",
            "/mode",
            "/quit",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _: next(prompts))

    def complete(self, messages):
        if messages[-1]["content"] in ("blocked", "denied", "approved"):
            return json.dumps(
                {"tool": "create_file", "arguments": {"path": "result.txt", "content": "approved"}}
            )
        return "Done."

    monkeypatch.setattr(ModelAdapter, "complete", complete)
    assert (
        main(["--workspace", str(tmp_path), "--plan", "--audit-log", str(audit), "--no-stream"])
        == 0
    )
    rows = [json.loads(line) for line in audit.read_text().splitlines()]
    assert [row["reason"] for row in rows if row["event"] == "tool_decision"] == [
        "mode_blocked",
        "approval_denied",
        "user_confirmed",
    ]
    assert [row["mode"] for row in rows if row["event"] == "mode_change"] == ["act", "plan"]
    assert approvals.call_count == 3
    assert (tmp_path / "result.txt").read_text() == "approved"
    assert Sessions(tmp_path / "sessions.db", tmp_path.resolve()).load("latest")[3] is True
    output = capsys.readouterr().out
    assert "/resume <ID|latest>" in output and "Mode: plan" in output and "Session:" in output
