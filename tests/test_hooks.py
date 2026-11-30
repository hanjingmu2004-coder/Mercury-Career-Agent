"""Lifecycle integration, hook permissions, and private audit evidence."""

import json
import sys
from unittest.mock import Mock

import pytest

from mercury.context.budget import TokenBudget
from mercury.execution.config import Settings
from mercury.governance.hooks import HookConfig, Lifecycle
from mercury.lifecycle.coding import CodingAgent
from mercury.tooling.workspace import CommandPolicy, Workspace


def call(name, **arguments):
    return json.dumps({"tool": name, "arguments": arguments})


class Model:
    budget = TokenBudget(Settings())

    def __init__(self, *responses):
        self.responses = iter(responses)

    def complete(self, messages):
        return next(self.responses)


def create_agent(tmp_path, model, hooks, *, plan=False, allow=()):
    approval = Mock(return_value=True)
    workspace = Workspace(tmp_path, approval, CommandPolicy(allow=list(allow)))
    path = tmp_path / "events.jsonl"
    lifecycle = Lifecycle(
        workspace, plan, HookConfig.model_validate({"hooks": hooks}), path, Mock()
    )
    return CodingAgent(model, workspace, plan_only=plan, lifecycle=lifecycle), path, approval


def events(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def receipt(agent, index=2):
    return json.loads(agent.history[0][index]["content"])


def test_pre_tool_denial_blocks_approved_write_and_records_reason(tmp_path):
    agent, log, approval = create_agent(
        tmp_path,
        Model(call("create_file", path="a.py", content="sensitive_source"), "Stopped."),
        [{"id": "reject_write", "event": "pre_tool", "action": "deny", "tool": "create_file"}],
    )
    assert agent.run("private_task_text") == "Stopped."
    approval.assert_called_once()
    assert not (tmp_path / "a.py").exists()
    assert receipt(agent)["outcome"] == "hook_blocked"
    rows = events(log)
    assert [row["event"] for row in rows] == [
        "session_start",
        "task_start",
        "pre_tool",
        "hook_result",
        "tool_decision",
        "tool_result",
        "task_end",
    ]
    assert rows[4]["reason"] == "pre_tool_hook"
    assert rows[3]["callId"] == rows[4]["callId"] == rows[5]["callId"]
    assert "sensitive_source" not in log.read_text()
    assert "private_task_text" not in log.read_text()


def test_post_failure_is_separate_from_saved_success_and_hook_input_is_metadata(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MERCURY_LLM_API_KEY", "private_key_value")
    command = [
        sys.executable,
        "-c",
        "import os,sys,pathlib; assert 'MERCURY_LLM_API_KEY' not in os.environ; "
        "pathlib.Path('event.json').write_bytes(sys.stdin.buffer.read()); "
        "print('private_hook_output'); raise SystemExit(7)",
    ]
    agent, log, approval = create_agent(
        tmp_path,
        Model(call("create_file", path="a.py", content="private_source"), "Written."),
        [{"id": "after_write", "event": "post_tool", "action": "command", "argv": command}],
        allow=[command],
    )
    checkpoints = []

    def checkpoint(messages, executing=False):
        checkpoints.append(list(messages))

    assert agent.run("private_task", checkpoint=checkpoint) == "Written."
    assert approval.call_count == 1
    assert receipt(agent)["outcome"] == "completed"
    assert (tmp_path / "a.py").read_text() == "private_source"
    assert json.loads(checkpoints[-1][-1]["content"])["data"]["status"] == "written"
    rows = events(log)
    written = next(row for row in rows if row["event"] == "tool_result")
    failed = next(row for row in rows if row["event"] == "hook_result")
    assert written["toolStatus"] == "written" and written["sequence"] < failed["sequence"]
    assert failed["status"] == "failed" and failed["exitCode"] == 7
    sent = json.loads((tmp_path / "event.json").read_text())
    assert sent["event"] == "post_tool" and sent["callId"] == written["callId"]
    for secret in (
        "private_source",
        "private_task",
        "private_hook_output",
        "private_key_value",
        "argv",
    ):
        assert secret not in log.read_text() and secret not in (tmp_path / "event.json").read_text()


def test_pre_hook_timeout_blocks_one_operation_and_session_can_continue(tmp_path):
    (tmp_path / "exists.py").write_text("existing")
    command = [sys.executable, "-c", "import time; time.sleep(5)"]
    agent, log, _ = create_agent(
        tmp_path,
        Model(
            call("create_file", path="new.py", content="pass"),
            call("read_file", path="exists.py"),
            "Continued.",
        ),
        [
            {
                "id": "slow",
                "event": "pre_tool",
                "action": "command",
                "tool": "create_file",
                "argv": command,
                "timeout": 0.15,
            }
        ],
        allow=[command],
    )
    assert agent.run("Try then read") == "Continued."
    assert not (tmp_path / "new.py").exists()
    assert receipt(agent)["outcome"] == "hook_blocked"
    assert receipt(agent, 4)["outcome"] == "completed"
    assert any(row["status"] == "timed_out" for row in events(log))


def test_plan_skips_commands_at_every_hook_and_mode_denial_happens_before_hooks(tmp_path):
    (tmp_path / "existing.py").write_text("existing")
    command = [sys.executable, "-c", "open('executed', 'w').close()"]
    hooks = [
        {"id": name, "event": name, "action": "command", "argv": command}
        for name in ("session_start", "pre_tool", "post_tool", "task_end")
    ]
    agent, log, approval = create_agent(
        tmp_path,
        Model(
            call("create_file", path="new.py", content="pass"),
            call("read_file", path="existing.py"),
            "Done.",
        ),
        hooks,
        plan=True,
        allow=[command],
    )
    assert agent.run("Inspect") == "Done."
    approval.assert_not_called()
    assert not (tmp_path / "executed").exists() and not (tmp_path / "new.py").exists()
    rows = events(log)
    assert receipt(agent)["outcome"] == "mode_blocked"
    blocked = [row for row in rows if row.get("tool") == "create_file"]
    assert [row["event"] for row in blocked] == ["tool_decision", "tool_result"]
    assert [row["status"] for row in rows if row["event"] == "hook_result"] == ["skipped_plan"] * 4


def test_cancelled_post_hook_keeps_completed_tool_result(tmp_path, monkeypatch):
    agent, log, _ = create_agent(
        tmp_path,
        Model(call("create_file", path="a.py", content="pass")),
        [{"id": "after", "event": "post_tool", "action": "command", "argv": ["unused"]}],
    )

    def interrupt(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(agent.lifecycle, "run_hook", interrupt)
    with pytest.raises(KeyboardInterrupt):
        agent.run("Create")
    assert receipt(agent)["outcome"] == "completed"
    assert (tmp_path / "a.py").is_file()
    rows = events(log)
    assert rows[-2]["event"] == "hook_result" and rows[-2]["status"] == "cancelled"
    assert rows[-1]["event"] == "task_end" and rows[-1]["status"] == "cancelled"


def test_command_hook_requires_its_own_approval(tmp_path):
    (tmp_path / "a.py").write_text("pass")
    command = [sys.executable, "-c", "open('executed', 'w').close()"]
    agent, log, approval = create_agent(
        tmp_path,
        Model(call("read_file", path="a.py"), "Blocked."),
        [{"id": "requires_approval", "event": "pre_tool", "action": "command", "argv": command}],
    )
    approval.return_value = False
    assert agent.run("Read") == "Blocked."
    approval.assert_called_once()
    assert not (tmp_path / "executed").exists()
    assert receipt(agent)["outcome"] == "hook_blocked"
    assert any(row["status"] == "approval_denied" for row in events(log))
