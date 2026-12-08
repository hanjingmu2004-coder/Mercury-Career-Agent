import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
from threading import Thread

import httpx
import pytest

from mercury.context.budget import TokenBudget
from mercury.execution.config import Settings
from mercury.execution.runtime import IncompleteModelResponse, ModelContextLimit, ModelOutputLimit
from mercury.query.engine import CodingAgent
from mercury.query.verification import verification_command
from mercury.services.models.adapter import ModelAdapter
from mercury.tools.workspace import CommandPolicy, Workspace


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    (tmp_path / "app.py").write_bytes(b"first = 1\r\nsecond = 2\r\n")
    (tmp_path / "verify.py").write_text("assert 6 * 7 == 42\n", encoding="utf-8")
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


@pytest.mark.parametrize(("argv", "expected"), [
    (["bash", "-lc", "ls; echo ---; find src tests -type f 2>/dev/null | sort"], False),
    (["bash", "-lc", "npx tsc --noEmit && npx vitest run src/core"], True),
    (["bash", "-lc", "npx vitest run || true"], False),
    (["bash", "-lc", "npx vitest run; exit 0"], False),
    (["find", "src", "tests"], False),
    (["echo", "--noEmit"], False),
    (["pytest", "--collect-only"], False),
    (["npx.cmd", "vitest", "list"], False),
    (["npx.cmd", "tsc", "--noEmit"], True),
    (["npm.cmd", "run", "test:frontend"], True),
    (["node.exe", "node_modules/vitest/vitest.mjs", "run"], True),
    (["node.exe", r".\node_modules\typescript\bin\tsc", "--noEmit"], True),
    (["node.exe", "node_modules/vitest/vitest.mjs", "list"], False),
    (["node.exe", "scripts/vitest.mjs", "run"], False),
])
def test_verification_command_classifies_execution_not_argument_keywords(argv, expected):
    assert verification_command(argv) is expected


def test_successful_inspection_command_does_not_finalize_a_spec(repo):
    model = ScriptedModel(
        tool("run_command", argv=[sys.executable, "-c", "print('listed tests')"]),
        "Still missing.", "Still missing.", "Still missing.",
    )
    results = []
    agent = CodingAgent(model, Workspace(repo, lambda _: True), on_tool_result=results.append)
    assert "no successful tool receipt" in agent.run("Create sprite assets", spec_task=True)
    assert agent.last_turn_status == "incomplete"
    assert results[0].data["exitCode"] == 0
    assert "verification" not in results[0].data


def test_failed_spec_verification_keeps_diagnostic_reads_available(repo):
    (repo / "verify.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
    read = tool("read_file", path="app.py")
    model = ScriptedModel(
        tool("run_command", argv=[sys.executable, "verify.py"]),
        read, read, read, "Blocked.", "Blocked.", "Blocked.",
    )
    calls = []
    agent = CodingAgent(model, Workspace(repo, lambda _: True), on_tool=calls.append)
    assert "no successful tool receipt" in agent.run("Verify selected task", spec_task=True)
    assert calls == ["run_command", "read_file", "read_file", "read_file"]


@pytest.mark.skipif(os.name != "nt", reason="Windows npm launcher")
def test_bare_npx_uses_installed_node_launcher_under_approval(repo):
    approvals = []
    workspace = Workspace(repo, lambda preview: approvals.append(preview) or True)
    resolved = workspace.resolve_command(["npx", "--version"])
    if resolved[0] == "npx":
        pytest.skip("Standard Windows npm install not available")
    result = workspace.call("run_command", {"argv": ["npx", "--version"]})
    assert result["exitCode"] == 0
    assert len(approvals) == 1 and "npx-cli.js" in approvals[0]


@pytest.mark.skipif(os.name != "nt", reason="Windows npm launcher")
@pytest.mark.parametrize("launcher", ["node_modules/.bin/vitest", r".\node_modules\.bin\vitest.cmd"])
def test_local_node_launcher_uses_package_entry_under_approval(repo, launcher):
    entry = repo / "node_modules" / "vitest" / "vitest.mjs"
    entry.parent.mkdir(parents=True)
    entry.write_text("if (process.argv[2] !== 'run') process.exit(2);", encoding="utf-8")
    approvals = []
    workspace = Workspace(repo, lambda preview: approvals.append(preview) or True)
    result = workspace.call("run_command", {"argv": [launcher, "run"]})
    assert result["exitCode"] == 0
    assert len(approvals) == 1 and "vitest.mjs" in approvals[0]


def test_protocol_errors_leave_tool_budget_for_edit_and_verification(repo):
    model = ScriptedModel(
        tool("read_file", arguments={"path": ["app.py"]}),
        'Before executing:\n' + tool("read_file", path="app.py"),
        tool("unregistered_tool"),
        tool("create_file", path="new.py", content="answer = 42\n"),
        tool("run_command", argv=[sys.executable, "verify.py"]),
        "Implemented and tested.",
    )
    approvals = []
    workspace = Workspace(repo, lambda prompt: approvals.append(prompt) or True)
    agent = CodingAgent(model, workspace, max_steps=2)
    assert agent.run("Create new.py and test it") == "Implemented and tested."
    assert (repo / "new.py").read_text() == "answer = 42\n"
    assert len(approvals) == 2
    assert "Put parameters directly inside arguments" in str(model.requests[1])


def test_repeated_invalid_requests_have_a_separate_stop_reason(repo):
    model = ScriptedModel(*([tool("unregistered_tool")] * 8), "No operation executed.")
    workspace = Workspace(repo, lambda _: pytest.fail("Invalid requests cannot be approved"))
    agent = CodingAgent(model, workspace, max_steps=1)
    assert "Tool request repair limit reached." in agent.run("Create a new file")
    assert len(model.requests) == 9


def test_success_resets_repairs_and_nested_write_still_requires_approval(repo):
    invalid = [tool("unregistered_tool")] * 7
    model = ScriptedModel(
        *invalid,
        tool("read_file", path="app.py"),
        *invalid,
        tool("create_file", tool="create_file", arguments={"path": "new.py", "content": "answer = 42\n"}),
        tool("run_command", arguments={"argv": [sys.executable, "verify.py"]}),
        "Implemented and tested.",
    )
    approvals = []
    agent = CodingAgent(model, Workspace(repo, lambda preview: approvals.append(preview) or True), max_steps=2)
    assert agent.run("Create new.py and test it") == "Implemented and tested."
    assert (repo / "new.py").read_text() == "answer = 42\n"
    assert len(approvals) == 2


def test_nested_write_respects_plan_and_denied_approval(repo):
    request = tool("create_file", arguments={"path": "new.py", "content": "answer = 42\n"})
    for plan, outcome in [(True, "mode_blocked"), (False, "approval_denied")]:
        model = ScriptedModel(request, "No change.")
        agent = CodingAgent(model, Workspace(repo, lambda _: False), plan_only=plan)
        agent.run("Inspect the workspace")
        assert json.loads(model.requests[-1][-1]["content"])["outcome"] == outcome
        assert not (repo / "new.py").exists()


def test_new_inspection_evidence_leaves_steps_to_write_and_verify(repo):
    names = [f"module{index}.py" for index in range(20)]
    for name in names:
        (repo / name).write_text("value = 1", encoding="utf-8")
    reads = [tool("read_file", path=name) for name in names]
    model = ScriptedModel(
        *reads,
        tool("create_file", path="new.py", content="answer = 42\n"),
        tool("run_command", argv=[sys.executable, "verify.py"]),
        "Implemented and tested.",
    )
    approvals = []
    workspace = Workspace(repo, lambda prompt: approvals.append(prompt) or True)
    agent = CodingAgent(model, workspace, max_steps=2, plan_only=False)
    assert agent.run("Create new.py and test it") == "Implemented and tested."
    assert (repo / "new.py").exists()
    assert len(approvals) == 2


def test_progress_hook_stops_repeated_inspections(repo, monkeypatch):
    monkeypatch.setenv("MERCURY_STALL_LIMIT", "3")
    model = ScriptedModel(*([tool("read_file", path="app.py")] * 4), "No new evidence.")
    agent = CodingAgent(model, Workspace(repo, lambda _: False))
    assert "No new tool evidence after repeated attempts." in agent.run("Inspect app.py")
    assert agent.last_turn_status == "incomplete"
    assert len(model.requests) == 5


def test_spec_task_can_verify_existing_work_with_other_project_tasks_open(repo):
    model = ScriptedModel(
        tool("update_tasks", tasks=[{"title": "Future phase", "status": "pending"}]),
        tool("run_command", argv=[sys.executable, "verify.py"]),
        "Current spec verified.",
    )
    agent = CodingAgent(model, Workspace(repo, lambda _: True))
    assert agent.run("Review the current spec", spec_task=True) == "Current spec verified."
    assert agent.last_turn_status == "completed"


def test_spec_switches_repeated_inspection_to_verification_before_stall(repo):
    read = tool("read_file", path="app.py")
    model = ScriptedModel(
        read, tool("read_file", path="app.py", count=100), read,
        tool("run_command", argv=["bash", "-lc", "npx tsc --noEmit && npx vitest run 2>&1 | tail -n 20"]),
        tool("run_command", argv=[sys.executable, "verify.py"]),
        "Current spec verified.",
    )
    approvals, calls, phases, results = [], [], [], []
    agent = CodingAgent(
        model, Workspace(repo, lambda preview: approvals.append(preview) or True),
        on_tool=calls.append, on_tool_result=results.append,
        on_progress=lambda phase, step: phases.append(phase),
    )
    assert agent.run("Verify selected task", spec_task=True) == "Current spec verified."
    assert calls == ["read_file", "read_file", "run_command"]
    assert "verify" in phases
    assert [result.name for result in results if result.status == "verification_required"] == ["read_file", "run_command"]
    assert len(approvals) == 1


def test_spec_keeps_successful_receipt_but_does_not_complete_on_stall(repo, monkeypatch):
    monkeypatch.setenv("MERCURY_STALL_LIMIT", "2")
    test_command = tool("run_command", argv=[sys.executable, "verify.py"])
    read = tool("read_file", path="app.py")
    model = ScriptedModel(test_command, read, read, read, "Could not confirm the task.")
    phases = []
    agent = CodingAgent(
        model, Workspace(repo, lambda _: True),
        on_progress=lambda phase, step: phases.append(phase),
    )
    assert "Incomplete" in agent.run("Verify selected task", spec_task=True)
    assert agent.last_turn_status == "incomplete"
    assert "finalize" in phases


def test_spec_does_not_finalize_from_verification_before_a_later_write(repo, monkeypatch):
    monkeypatch.setenv("MERCURY_STALL_LIMIT", "2")
    test_command = tool("run_command", argv=[sys.executable, "verify.py"])
    model = ScriptedModel(
        test_command,
        tool("create_file", path="new.py", content="answer = 42\n"),
        tool("unregistered_tool"),
        tool("unregistered_tool"),
        "Needs another verification.",
    )
    agent = CodingAgent(model, Workspace(repo, lambda _: True))
    assert "no successful tool receipt" in agent.run("Verify selected task", spec_task=True)
    assert agent.last_turn_status == "incomplete"


@pytest.mark.parametrize("approved", [True, False])
def test_spec_uses_project_test_script_when_model_keeps_reading(repo, approved):
    (repo / "package.json").write_text(
        json.dumps({"scripts": {"test": "node --version"}}), encoding="utf-8"
    )
    read = tool("read_file", path="app.py")
    model = ScriptedModel(tool("create_file", path="new.py", content="pass"), read, read, read, "Finished.")
    approvals, results = [], []
    agent = CodingAgent(
        model, Workspace(repo, lambda preview: approvals.append(preview) or
                         (approved if '"test"' in preview else True)),
        on_tool_result=results.append,
    )
    agent.run("Verify selected task", spec_task=True)
    assert len(approvals) == 2
    assert '"test"' in approvals[-1]
    command = results[-1]
    assert command.name == "run_command"
    assert command.status == ("completed" if approved else "approval_denied")
    if approved:
        assert command.data["exitCode"] == 0
    assert agent.last_turn_status == ("completed" if approved else "blocked")


def test_spec_repairs_tool_request_and_implements_before_testing(repo):
    class RepairingModel(ScriptedModel):
        def repair_tool_request(self, messages):
            assert "Recover the current task" in messages[-1]["content"]
            return tool("create_file", path="new.py", content="answer = 42\n")

    (repo / "verify.py").write_text("from new import answer\nassert answer == 42\n", encoding="utf-8")
    model = RepairingModel(
        '{"tool":"create_file","arguments":',
        tool("run_command", argv=[sys.executable, "verify.py"]),
        "Verified.",
    )
    approvals, phases = [], []
    agent = CodingAgent(
        model, Workspace(repo, lambda preview: approvals.append(preview) or True),
        on_progress=lambda phase, step: phases.append(phase),
    )
    assert agent.run("Implement selected task", spec_task=True) == "Verified."
    assert "repair" in phases
    assert (repo / "new.py").read_text() == "answer = 42\n"
    assert len(approvals) == 2


@pytest.mark.parametrize("recovers", [True, False])
def test_spec_retries_model_disconnect_after_verification_without_replaying_command(repo, recovers):
    class DisconnectingModel(ScriptedModel):
        def complete(self, messages):
            response = super().complete(messages)
            if isinstance(response, Exception):
                raise response
            return response

    disconnected = IncompleteModelResponse("Model connection closed before completion.")
    model = DisconnectingModel(
        tool("run_command", argv=[sys.executable, "verify.py"]),
        disconnected,
        "Verified." if recovers else disconnected,
    )
    approvals = []
    agent = CodingAgent(model, Workspace(repo, lambda preview: approvals.append(preview) or True))
    if recovers:
        assert agent.run("Verify selected task", spec_task=True) == "Verified."
        assert agent.last_turn_status == "completed"
    else:
        with pytest.raises(IncompleteModelResponse):
            agent.run("Verify selected task", spec_task=True)
        assert agent.last_turn_status == "interrupted"
    assert len(approvals) == 1
    assert "do not repeat finished operations" in model.requests[-1][-1]["content"]


def test_duplicate_inspection_envelope_is_normalized_but_conflicting_name_is_rejected(repo):
    model = ScriptedModel(
        tool("read_file", tool="read_file", arguments={"path": "app.py"}),
        tool("read_file", tool="create_file", arguments={"path": "app.py"}),
        "Inspected.",
    )
    workspace = Workspace(repo, lambda _: pytest.fail("Inspection cannot request approval"))
    agent = CodingAgent(model, workspace, max_steps=2)
    assert agent.run("Inspect app.py") == "Inspected."
    assert json.loads(model.requests[1][-1]["content"])["outcome"] == "completed"
    assert json.loads(model.requests[1][-2]["content"]) == {"tool": "read_file", "arguments": {"path": "app.py"}}
    assert json.loads(model.requests[2][-1]["content"])["outcome"] == "invalid_arguments"


def test_prose_before_tool_request_gets_repaired_before_dispatch(repo):
    approvals = []
    command = tool("run_command", argv=[sys.executable, "-c", "print('verified')"])
    model = ScriptedModel("I will check the workspace.\n\n" + command, command, "Checked.")
    workspace = Workspace(repo, lambda preview: approvals.append(preview) or True)
    assert CodingAgent(model, workspace).run("Check workspace") == "Checked."
    assert json.loads(model.requests[1][-1]["content"])["outcome"] == "invalid_request"
    assert json.loads(model.requests[2][-1]["content"])["outcome"] == "completed"
    assert len(approvals) == 1


def test_html_preview_launches_only_approved_workspace_file(repo, monkeypatch):
    from mercury.tools.contracts import ToolCall

    path = repo / "game.html"
    path.write_text("<!doctype html>", encoding="utf-8")
    urls = []
    monkeypatch.setattr("mercury.tools.workspace.webbrowser.open_new_tab", lambda url: urls.append(url) or True)
    request = ToolCall(tool="open_html_preview", arguments={"path": "game.html"})
    denied = Workspace(repo, lambda _: False)
    assert denied.registry.execute(request).status == "approval_denied"
    assert denied.registry.execute(request, plan_only=True).status == "mode_blocked"
    assert not urls
    allowed = Workspace(repo, lambda _: True)
    model = ScriptedModel(tool("open_html_preview", path="game.html"), "Opened.")
    assert CodingAgent(model, allowed).run("帮我本地跑起来") == "Opened."
    assert "open_html_preview" in model.requests[0][0]["content"]
    assert json.loads(model.requests[1][-1]["content"])["data"]["status"] == "opened"
    assert urls == [path.as_uri()]


def test_run_locally_does_not_finish_at_version_check(repo, monkeypatch):
    path = repo / "app.html"
    path.write_text("<!doctype html>", encoding="utf-8")
    urls = []
    monkeypatch.setattr("mercury.tools.workspace.webbrowser.open_new_tab", lambda url: urls.append(url) or True)
    model = ScriptedModel(
        tool("run_command", argv=[sys.executable, "--version"]),
        "Python is available. All done.",
        tool("open_html_preview", path="app.html"),
        "Opened the app.",
    )
    agent = CodingAgent(model, Workspace(repo, lambda _: True))
    assert agent.run("帮我本地跑起来") == "Opened the app."
    assert any("No launch was confirmed" in message["content"] for message in model.requests[2])
    assert urls == [path.as_uri()]


def test_local_service_only_confirms_successful_loopback_route(repo):
    class Server(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/ready" else 404)
            self.end_headers()

    workspace = Workspace(repo, lambda _: True)
    with ThreadingHTTPServer(("127.0.0.1", 0), Server) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_port
            result = workspace.call("check_local_service", {"port": port, "path": "/ready"})
            assert result["status"] == "ready" and result["httpStatus"] == 200
            with pytest.raises(OSError, match="success status"):
                workspace.call("check_local_service", {"port": port, "path": "/missing"})
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("task", ["做一个贪吃蛇小游戏", "帮我生成一个俄罗斯方块小游戏"])
def test_implementation_turn_continues_after_plan_only_answer(repo, task):
    model = ScriptedModel(
        "Here is the implementation plan.",
        tool("create_file", path="snake.html", content="<!doctype html>"),
        "File created.",
    )
    agent = CodingAgent(model, Workspace(repo, lambda _: True))
    assert agent.run(task) == "File created."
    assert (repo / "snake.html").is_file()
    assert any("Continue now" in message["content"] for message in model.requests[1])
    assert not any(message["content"] == "Here is the implementation plan." for message in model.requests[1])


def test_implementation_waits_for_requested_verification_and_open_checklist(repo):
    script = repo / "test_created.py"
    script.write_text("from pathlib import Path\nassert Path('new.py').is_file()\n", encoding="utf-8")
    model = ScriptedModel(
        tool("update_tasks", tasks=[{"title": "Verify artifact", "status": "in_progress"}]),
        tool("create_file", path="new.py", content="pass"),
        "Finished writing.",
        tool("run_command", argv=[sys.executable, str(script)]),
        "Verified.",
        tool("update_tasks", tasks=[{"title": "Verify artifact", "status": "done"}]),
        "Implemented and verified.",
    )
    agent = CodingAgent(model, Workspace(repo, lambda _: True))
    assert agent.run("Create a module and test it") == "Implemented and verified."
    assert any("no successful tool receipt" in message["content"] for message in model.requests[3])
    assert any("unfinished items" in message["content"] for message in model.requests[5])
    assert not any("no successful tool receipt" in message["content"] for message in model.requests[5])


def test_stalled_implementation_reports_incomplete_after_bounded_retries(repo):
    model = ScriptedModel(*["Here is a plan."] * 3)
    result = CodingAgent(model, Workspace(repo, lambda _: False)).run("Create a game")
    assert result.startswith("Incomplete")
    assert len(model.requests) == 3


def test_output_limit_retries_with_small_edits_before_any_tool_executes(repo):
    class LimitedModel(ScriptedModel):
        def complete(self, messages):
            if not self.requests:
                self.requests.append(list(messages))
                raise ModelOutputLimit("Truncated")
            return super().complete(messages)

    calls = []
    model = LimitedModel(tool("create_file", path="small.html", content="<!doctype html>"), "Done.")
    agent = CodingAgent(model, Workspace(repo, lambda _: True), on_tool=calls.append)
    assert agent.run("Create a game") == "Done."
    assert calls == ["create_file"]
    assert any("successive small edit_file calls" in message["content"] for message in model.requests[1])


def test_context_rejection_compacts_large_write_and_preserves_receipt(repo):
    class ContextModel(ScriptedModel):
        def complete(self, messages):
            if len(self.requests) == 1:
                self.requests.append(list(messages))
                raise ModelContextLimit("Context limit")
            return super().complete(messages)

    calls, progress = [], []
    model = ContextModel(tool("create_file", path="large.txt", content="x" * 14000), "File written.")
    agent = CodingAgent(
        model, Workspace(repo, lambda _: True), on_tool=calls.append,
        on_progress=lambda phase, step: progress.append((phase, step)),
    )
    assert agent.run("Create a file") == "File written."
    assert calls == ["create_file"] and (repo / "large.txt").stat().st_size == 14000
    assert any(phase == "compact" for phase, _ in progress)
    assert model.budget.count(model.requests[2]) < model.budget.count(model.requests[1])
    assert any("confirmed_success" in message["content"] or '"status": "written"' in message["content"]
               for message in model.requests[2])


def test_reported_context_exhaustion_does_not_end_open_checklist(repo):
    model = ScriptedModel(
        tool("update_tasks", tasks=[{"title": "Write module", "status": "in_progress"}]),
        "当前上下文预算已耗尽。",
        tool("create_file", path="module.py", content="pass"),
        tool("update_tasks", tasks=[{"title": "Write module", "status": "done"}]),
        "Finished.",
    )
    agent = CodingAgent(model, Workspace(repo, lambda _: True))
    assert agent.run("Continue the pending task") == "Finished."
    assert (repo / "module.py").exists()
    assert any("guessed context limit" in message["content"] for message in model.requests[2])


@pytest.mark.parametrize("complete", [True, False])
def test_deepseek_dsml_is_hidden_and_requires_a_complete_request(repo, complete):
    tag = "｜｜DSML｜｜"
    response = (
        f"Inspecting.\n<{tag} calls>\n<{tag} invoke name=\"list_files\">"
        f"<{tag} parameter name=\"limit\" string=\"false\">1</{tag} parameter>"
        f"</{tag} invoke>"
    )
    if complete:
        response += f"</{tag} calls>"

    class StreamingModel(ScriptedModel):
        def complete(self, messages, on_delta=None):
            reply = super().complete(messages)
            for char in reply:
                on_delta(char)
            return reply

    model = StreamingModel(response, "Done.")
    calls, visible = [], []
    agent = CodingAgent(model, Workspace(repo, lambda _: False), on_tool=calls.append)
    assert agent.run("List files", on_text=visible.append) == "Done."
    assert "DSML" not in "".join(visible)
    assert calls == (["list_files"] if complete else [])
    receipt = json.loads(model.requests[1][-1]["content"])
    assert receipt["outcome"] == ("completed" if complete else "invalid_request")


def test_deepseek_tool_calls_prefix_accepts_only_one_complete_json_request(repo):
    wrapped = "<｜｜DSML｜｜tool_calls>\n" + tool("list_files", limit=1)
    model = ScriptedModel(wrapped, "Read complete.")
    calls = []
    agent = CodingAgent(model, Workspace(repo, lambda _: False), on_tool=calls.append)
    assert agent.run("List files") == "Read complete."
    assert calls == ["list_files"]
    assert "DSML" not in model.requests[1][-2]["content"]
    assert CodingAgent(
        ScriptedModel(wrapped + "\nextra text", "Rejected."),
        Workspace(repo, lambda _: False), on_tool=lambda _: pytest.fail("Invalid request ran"),
    ).run("List files") == "Rejected."


def test_cancel_after_model_response_prevents_tool_dispatch_and_allows_follow_up(repo):
    model = ScriptedModel(tool("create_file", path="cancelled.py", content="pass"), "Follow-up.")
    agent = CodingAgent(model, Workspace(repo, lambda _: pytest.fail("Approval after cancellation")))

    def cancel_after_response():
        if model.requests:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        agent.run("Write a file", check_cancelled=cancel_after_response)
    assert not (repo / "cancelled.py").exists()
    assert agent.run("Use a different approach") == "Follow-up."
    assert any("Turn cancelled" in message["content"] for message in model.requests[-1])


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
    "worktree,plan,path,outcome",
    [
        (True, False, "allowed.py", "completed"),
        (True, False, "other.py", "approval_denied"),
        (False, False, "allowed.py", "approval_denied"),
        (True, True, "allowed.py", "mode_blocked"),
    ],
)
def test_worktree_write_policy_is_path_and_mode_scoped(repo, worktree, plan, path, outcome):
    workspace = Workspace(
        repo, lambda _: False, CommandPolicy(allow_worktree_writes=["allowed.py"]),
        new_worktree=worktree,
    )
    model = ScriptedModel(tool("create_file", path=path, content="pass"), "Done.")
    CodingAgent(model, workspace, plan_only=plan).run("Create a file")
    assert json.loads(model.requests[1][-1]["content"])["outcome"] == outcome
    assert (repo / path).exists() is (outcome == "completed")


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
        "paths": ["verify.py"],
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
