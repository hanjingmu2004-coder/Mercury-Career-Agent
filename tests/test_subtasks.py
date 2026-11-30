import json
import time

import pytest

from mercury.execution.config import Settings
from mercury.lifecycle.subtasks import (
    StartTask,
    Subtasks,
    TaskId,
    TaskOutput,
    run_agent,
    run_readonly,
)
from mercury.tooling.model import ModelAdapter
from mercury.tooling.workspace import Workspace


def slow():
    time.sleep(30)


def test_readonly_worker_rejects_writes_and_commands_and_returns_evidence(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("value = 1", encoding="utf-8")
    replies = iter(
        [
            {"tool": "edit_file", "arguments": {"path": "app.py", "old": "1", "new": "2"}},
            {"tool": "run_command", "arguments": {"argv": ["something"]}},
            {"tool": "read_file", "arguments": {"path": "app.py"}},
            "Found value in app.py:1.",
        ]
    )

    def complete(self, messages):
        assert '"edit_file"' not in messages[0]["content"]
        assert '"run_command"' not in messages[0]["content"]
        answer = next(replies)
        return json.dumps(answer) if isinstance(answer, dict) else answer

    monkeypatch.setattr(ModelAdapter, "complete", complete)
    result = run_readonly(Settings(), tmp_path, "Locate value", 6)
    assert result == {
        "status": "completed",
        "summary": "Found value in app.py:1.",
        "locations": [{"path": "app.py", "line": 1}],
    }
    assert (tmp_path / "app.py").read_text() == "value = 1"


def test_cancel_and_failed_worker_leave_main_workspace_usable(tmp_path):
    (tmp_path / "app.py").write_text("value = 1", encoding="utf-8")
    workspace = Workspace(tmp_path, lambda _: False)
    tasks = Subtasks(workspace, Settings())
    try:
        running = tasks.launch(slow, ())
        assert tasks.stop(TaskId(taskId=running["taskId"]))["status"] == "cancelled"
        assert not tasks.get(running["taskId"]).process.is_alive()
        failed = tasks.start_readonly(StartTask(task="Investigate"))
        assert tasks.output(TaskOutput(taskId=failed["taskId"], wait=10))["status"] == "failed"
        assert workspace.call("read_file", {"path": "app.py"})["lines"] == ["value = 1"]
    finally:
        tasks.close()


def test_writable_agent_has_file_tools_without_command_access(tmp_path, monkeypatch):
    replies = iter(
        [
            json.dumps({"tool": "run_command", "arguments": {"argv": ["echo", "unsafe"]}}),
            json.dumps({"tool": "create_file", "arguments": {"path": "app.py", "content": "pass"}}),
            "Created app.py:1.",
        ]
    )

    def complete(self, messages):
        assert '"run_command"' not in messages[0]["content"]
        if messages[-1]["content"].startswith('{"toolResult": "run_command"'):
            assert json.loads(messages[-1]["content"])["outcome"] == "unknown_tool"
        return next(replies)

    monkeypatch.setattr(ModelAdapter, "complete", complete)
    result = run_agent(Settings(), tmp_path, "Create app.py", 4, writable=True)
    assert result["status"] == "completed"
    assert (tmp_path / "app.py").read_text() == "pass"


def write_fixture(settings, root, task, steps, writable):
    assert writable
    (root / "app.py").write_bytes(b"value = 2\n")
    return {
        "status": "completed",
        "summary": "Updated app.py",
        "locations": [{"path": "app.py", "line": 1}],
    }


def test_writable_worktree_review_test_and_separate_apply_approval(tmp_path, monkeypatch):
    import subprocess
    import sys
    from pathlib import Path

    root = tmp_path / "repo"
    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
    subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=root, check=True)
    (root / "app.py").write_bytes(b"value = 1\n")
    (root / "verify.py").write_bytes(b"from app import value\nassert value == 2\n")
    subprocess.run(["git", "add", "--", "app.py", "verify.py"], cwd=root, check=True)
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
            "-qm",
            "base",
        ],
        cwd=root,
        check=True,
    )
    folder = tmp_path / "isolated"
    folder.mkdir()
    monkeypatch.setattr("mercury.lifecycle.subtasks.tempfile.mkdtemp", lambda **kw: str(folder))
    monkeypatch.setattr("mercury.lifecycle.subtasks.run_agent", write_fixture)
    approvals = []
    choices = iter([True, True, False, True, True])
    workspace = Workspace(root, lambda preview: approvals.append(preview) or next(choices))
    tasks = Subtasks(workspace, Settings())
    tasks.register(writable=True)
    try:
        assert "start_write_subtask" not in workspace.catalog(plan_only=True)
        launch = workspace.call("start_write_subtask", {"task": "Update app.py"})
        task_id = launch["taskId"]
        assert tasks.output(TaskOutput(taskId=task_id, wait=15))["status"] == "completed"
        target = Path(launch["worktree"])
        assert target != root and (target / "app.py").read_bytes() == b"value = 2\n"
        assert (root / "app.py").read_bytes() == b"value = 1\n"
        test = workspace.call(
            "test_subtask", {"taskId": task_id, "argv": [sys.executable, "-B", "verify.py"]}
        )
        assert test["exitCode"] == 0
        review = workspace.call("review_subtask", {"taskId": task_id})
        assert review["tests"][0]["exitCode"] == 0
        assert "app.py" in review["diff"] and "+value = 2" in review["diff"]
        apply = {"taskId": task_id, "snapshot": review["snapshot"]}
        assert workspace.call("apply_subtask", apply)["status"] == "denied"
        assert (root / "app.py").read_bytes() == b"value = 1\n"
        (target / "app.py").write_bytes(b"value = 3\n")
        with pytest.raises(ValueError, match="Review the new patch"):
            workspace.call("apply_subtask", apply)
        assert (root / "app.py").read_bytes() == b"value = 1\n"
        (target / "app.py").write_bytes(b"value = 2\n")
        assert workspace.call("apply_subtask", apply)["status"] == "written"
        assert (root / "app.py").read_bytes() == b"value = 2\n"
        assert all("+value = 2" in preview for preview in approvals[2:])
    finally:
        tasks.close()
