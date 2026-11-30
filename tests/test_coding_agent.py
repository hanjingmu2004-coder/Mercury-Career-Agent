import json
from pathlib import Path
import subprocess
import sys

import httpx
import pytest

from mercury.context.budget import TokenBudget
from mercury.execution.config import Settings
from mercury.execution.runtime import IncompleteModelResponse
from mercury.lifecycle.coding import CodingAgent
from mercury.tooling.model import ModelAdapter
from mercury.tooling.workspace import CommandPolicy, Workspace


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    (tmp_path / "app.py").write_bytes(b"first = 1\r\nsecond = 2\r\n")
    (tmp_path / ".gitignore").write_text("ignore.txt\n", encoding="utf-8")
    (tmp_path / "ignore.txt").write_text("second", encoding="utf-8")
    return tmp_path


class ScriptedModel:
    budget = TokenBudget(Settings())

    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def complete(self, messages):
        self.requests.append(list(messages))
        return next(self.responses)


def tool(name, **arguments):
    return json.dumps({"tool": name, "arguments": arguments})


def test_model_reads_edits_verifies_and_continues_conversation(repo):
    approvals = []
    model = ScriptedModel(
        tool("read_file", path="app.py"),
        tool("edit_file", path="app.py", old="first = 1\nsecond", new="first = 3\nsecond"),
        tool("run_command", argv=[sys.executable, "app.py"]),
        "Updated and verified.",
        "The value is 3.",
    )
    agent = CodingAgent(model, Workspace(repo, lambda preview: approvals.append(preview) or True))
    assert agent.run("Change first to 3") == "Updated and verified."
    assert (repo / "app.py").read_bytes() == b"first = 3\r\nsecond = 2\r\n"
    assert len(approvals) == 2
    assert "+first = 3" in approvals[0]
    assert json.loads(model.requests[3][-1]["content"])["data"]["exitCode"] == 0
    assert agent.run("What was the result?") == "The value is 3."
    assert any(m["content"] == "Change first to 3" for m in model.requests[-1])


def test_plan_mode_rejects_mutations_and_search_honors_gitignore(repo):
    def unexpected_approval(preview):
        pytest.fail(preview)

    workspace = Workspace(repo, unexpected_approval)
    assert [hit["path"] for hit in workspace.call("search", {"query": "second"})["matches"]] == [
        "app.py"
    ]
    model = ScriptedModel(tool("create_file", path="new.py", content="pass"), "Plan ready.")
    agent = CodingAgent(model, workspace, plan_only=True)
    assert agent.run("Plan a new file") == "Plan ready."
    assert not (repo / "new.py").exists()
    assert json.loads(model.requests[1][-1]["content"])["data"]["status"] == "error"


@pytest.mark.parametrize(
    "plan,approved,outcome,prompted",
    [
        (True, True, "mode_blocked", False),
        (False, False, "approval_denied", True),
        (False, True, "completed", True),
    ],
)
def test_write_dispatch_uses_same_mode_and_approval_gate(repo, plan, approved, outcome, prompted):
    approvals = []
    model = ScriptedModel(tool("create_file", path="new.py", content="pass"), "Done.")
    workspace = Workspace(repo, lambda preview: approvals.append(preview) or approved)
    agent = CodingAgent(model, workspace, plan_only=plan)
    assert agent.run("Create a file") == "Done."
    receipt = json.loads(model.requests[1][-1]["content"])
    assert receipt["outcome"] == outcome
    assert bool(approvals) is prompted
    assert (repo / "new.py").exists() is (outcome == "completed")


@pytest.mark.parametrize(
    "response,outcome",
    [
        ('{"tool":"create_file","arguments":[]}', "invalid_request"),
        (tool("create_file", path="new.py"), "invalid_arguments"),
        (tool("missing_tool"), "unknown_tool"),
    ],
)
def test_invalid_tool_input_is_returned_to_model_without_approval(repo, response, outcome):
    model = ScriptedModel(response, "Corrected.")
    agent = CodingAgent(model, Workspace(repo, lambda _: pytest.fail("Unexpected approval")))
    assert agent.run("Try a tool") == "Corrected."
    assert json.loads(model.requests[1][-1]["content"])["outcome"] == outcome
    assert not (repo / "new.py").exists()


@pytest.mark.parametrize("finish_reason", [None, "length"])
def test_unfinished_model_stream_cannot_dispatch_complete_looking_json(
    repo, monkeypatch, finish_reason
):
    request = tool("create_file", path="new.py", content="pass")
    packet = {"choices": [{"delta": {"content": request}, "finish_reason": finish_reason}]}
    original = httpx.Client
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="data: " + json.dumps(packet) + "\n\n",
        )
    )
    monkeypatch.setattr(httpx, "Client", lambda **kw: original(transport=transport, **kw))
    agent = CodingAgent(
        ModelAdapter(Settings(llm_key="test")),
        Workspace(repo, lambda _: pytest.fail("Unfinished output reached approval")),
    )
    with pytest.raises(IncompleteModelResponse):
        agent.run("Create a file", on_text=lambda _: pytest.fail("Tool request leaked to stdout"))
    assert len(agent.history[0]) == 2
    assert "Model output was interrupted" in agent.history[0][-1]["content"]
    assert not (repo / "new.py").exists()


def test_interrupt_during_approval_records_cancelled_tool(repo):
    def interrupt(_):
        raise KeyboardInterrupt

    model = ScriptedModel(tool("create_file", path="new.py", content="pass"))
    agent = CodingAgent(model, Workspace(repo, interrupt))
    with pytest.raises(KeyboardInterrupt):
        agent.run("Create a file")
    receipt = json.loads(agent.history[0][2]["content"])
    assert receipt["outcome"] == "cancelled"
    assert receipt["data"]["outcomeVerified"] is False
    assert not (repo / "new.py").exists()


def test_list_excludes_files_deleted_from_working_tree(repo):
    subprocess.run(["git", "add", "app.py"], cwd=repo, check=True)
    (repo / "app.py").unlink()
    workspace = Workspace(repo, lambda preview: False)
    assert workspace.call("list_files", {"pattern": "*.py"}) == {
        "paths": [],
        "hasMore": False,
    }


def test_workspace_instructions_and_read_only_git_diff(repo):
    (repo / "CLAUDE.md").write_text("Use repository conventions.", encoding="utf-8")
    (repo / "AGENTS.md").write_text("Use pytest for verification.", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=repo, check=True)
    (repo / "app.py").write_bytes(b"first = 9\r\nsecond = 2\r\n")
    model = ScriptedModel(tool("git_diff", path="app.py"), "The first assignment changed.")
    agent = CodingAgent(model, Workspace(repo, lambda _: False), plan_only=True)
    assert agent.run("Review the diff") == "The first assignment changed."
    assert "Use repository conventions." in model.requests[0][1]["content"]
    assert "Use pytest for verification." in model.requests[0][2]["content"]
    diff = json.loads(model.requests[1][-1]["content"])["data"]
    assert "+first = 9" in diff["diff"]
    assert diff["nextOffset"] is None


def test_plan_checklist_survives_into_later_model_calls(repo):
    tasks = [{"title": "Inspect app.py", "status": "in_progress"}]
    model = ScriptedModel(tool("update_tasks", tasks=tasks), "Plan recorded.", "Still inspecting.")
    workspace = Workspace(repo, lambda _: False)
    agent = CodingAgent(model, workspace, plan_only=True)
    assert agent.run("Plan the refactor") == "Plan recorded."
    assert workspace.tasks == tasks
    agent.run("What is the current task?")
    assert any("Current session checklist" in item["content"] for item in model.requests[-1])


def test_streamed_tool_json_stays_hidden_and_tool_result_survives_cancellation(repo):
    class CancellingModel(ScriptedModel):
        def complete(self, messages, on_delta=None):
            if self.requests:
                on_delta("Partial answer")
                raise KeyboardInterrupt
            response = super().complete(messages)
            on_delta(response[:3])
            on_delta(response[3:])
            return response

    agent = CodingAgent(
        CancellingModel(tool("read_file", path="app.py")), Workspace(repo, lambda _: False)
    )
    output = []
    with pytest.raises(KeyboardInterrupt):
        agent.run("Read app.py", on_text=output.append)
    assert output == ["Partial answer"]
    assert json.loads(agent.history[0][2]["content"])["toolResult"] == "read_file"
    assert "cancelled" in agent.history[0][-1]["content"]


def test_batch_edit_previews_all_files_and_rolls_back_if_a_later_write_fails(repo, monkeypatch):
    other = repo / "other.py"
    other.write_bytes(b"third = 3\n")
    previews = []
    workspace = Workspace(repo, lambda preview: previews.append(preview) or True)
    publish = workspace.publish

    def fail_second(relative, before, after):
        if relative == "other.py":
            raise OSError("file is locked")
        publish(relative, before, after)

    arguments = {
        "changes": [
            {"path": "app.py", "old": "first = 1", "new": "first = 4"},
            {"path": "other.py", "old": "third = 3", "new": "third = 5"},
        ]
    }
    monkeypatch.setattr(workspace, "publish", fail_second)
    with pytest.raises(OSError, match="locked"):
        workspace.call("edit_files", arguments)
    assert len(previews) == 1
    assert "+first = 4" in previews[0] and "+third = 5" in previews[0]
    assert (repo / "app.py").read_bytes() == b"first = 1\r\nsecond = 2\r\n"
    assert other.read_bytes() == b"third = 3\n"

    monkeypatch.setattr(workspace, "publish", publish)
    assert workspace.call("edit_files", arguments)["paths"] == ["app.py", "other.py"]
    assert (repo / "app.py").read_bytes() == b"first = 4\r\nsecond = 2\r\n"
    assert other.read_bytes() == b"third = 5\n"


def test_file_scope_and_stale_approval(repo):
    def mutate_during_approval(preview):
        (repo / "app.py").write_bytes(b"external change\n")
        return True

    workspace = Workspace(repo, mutate_during_approval)
    for name in ("../outside", ".git/config", str(Path(repo) / "app.py")):
        with pytest.raises(ValueError):
            workspace.call("read_file", {"path": name})

    with pytest.raises(ValueError, match="changed while awaiting approval"):
        workspace.call("edit_file", {"path": "app.py", "old": "1", "new": "3"})
    assert (repo / "app.py").read_bytes() == b"external change\n"
    workspace = Workspace(repo, lambda preview: False)
    assert (
        workspace.call("create_file", {"path": "new.py", "content": "pass"})["status"] == "denied"
    )
    assert not (repo / "new.py").exists()


def test_command_policy_uses_exact_arguments_and_deny_takes_precedence(repo):
    run = [sys.executable, "app.py"]
    blocked = [sys.executable, "app.py", "--blocked"]
    confirmations = []
    workspace = Workspace(
        repo,
        lambda preview: confirmations.append(preview) or False,
        CommandPolicy(allow=[run, blocked], deny=[blocked]),
    )
    assert workspace.call("run_command", {"argv": run})["exitCode"] == 0
    assert workspace.call("run_command", {"argv": blocked})["status"] == "denied"
    assert not confirmations
    assert workspace.call("run_command", {"argv": [*run, "--extra"]})["status"] == "denied"
    assert len(confirmations) == 1


def test_unknown_command_retry_requires_fresh_confirmation_even_when_allowlisted(repo):
    argv = [sys.executable, "app.py"]
    request = tool("run_command", argv=argv)
    model = ScriptedModel(request, "Retry was not approved.")
    previews = []
    workspace = Workspace(
        repo, lambda preview: previews.append(preview) or False, CommandPolicy(allow=[argv])
    )
    agent = CodingAgent(model, workspace)
    agent.history = [
        [
            {"role": "user", "content": "Run the workspace test"},
            {"role": "assistant", "content": request},
            {
                "role": "user",
                "content": json.dumps(
                    {"toolResult": "run_command", "outcome": "outcome_unknown", "data": {}}
                ),
            },
            {"role": "assistant", "content": "Recovered interrupted turn."},
        ]
    ]
    assert agent.run("Continue") == "Retry was not approved."
    assert "Prior execution outcome is unknown" in previews[0]
    assert "Recheck before retry" in model.requests[0][1]["content"]
    assert json.loads(model.requests[1][-1]["content"])["outcome"] == "approval_denied"
