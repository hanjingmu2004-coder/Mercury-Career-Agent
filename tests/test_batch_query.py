import json
import subprocess
from dataclasses import replace
from threading import Barrier

import pytest

from mercury.context.budget import TokenBudget
from mercury.context.compaction import tool_evidence
from mercury.execution.config import Settings
from mercury.query.engine import CodingAgent
from mercury.tools.workspace import Workspace


class Model:
    budget = TokenBudget(Settings())

    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def complete(self, messages):
        self.requests.append(messages)
        return next(self.responses)


def batch(*calls):
    return json.dumps({"tool_calls": [{"tool": name, "arguments": args} for name, args in calls]})


def test_query_parallel_reads_preserve_history_and_checkpoints(tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    (tmp_path / "a.py").write_text("a = 1\n")
    (tmp_path / "b.py").write_text("b = 2\n")
    workspace = Workspace(tmp_path, lambda _: pytest.fail("Unexpected approval"))
    spec = workspace.registry.specs["read_file"]
    original = spec.handler
    barrier = Barrier(2, timeout=5)

    def read(args):
        barrier.wait()
        return original(args)

    workspace.registry.specs["read_file"] = replace(spec, handler=read)
    model = Model(batch(("read_file", {"path": "a.py"}), ("read_file", {"path": "b.py"})), "Done.")
    checkpoints = []
    agent = CodingAgent(model, workspace)
    assert agent.run("Inspect the files", checkpoint=lambda messages, **_: checkpoints.append(list(messages))) == "Done."
    evidence = list(tool_evidence(agent.history[-1]))
    assert [item[0].arguments["path"] for item in evidence] == ["a.py", "b.py"]
    assert all(item[1]["state"] == "confirmed_result" for item in evidence)
    assert len(checkpoints) >= 3


def test_mixed_batch_is_rejected_before_any_execution(tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    (tmp_path / "a.py").write_text("a = 1\n")
    request = batch(("read_file", {"path": "a.py"}),
                    ("create_file", {"path": "b.py", "content": "b = 2"}))
    model = Model(request, "No changes.")
    approvals, calls = [], []
    agent = CodingAgent(model, Workspace(tmp_path, lambda value: approvals.append(value) or True), on_tool=calls.append)
    assert agent.run("Inspect the files") == "No changes."
    assert not (tmp_path / "b.py").exists()
    assert calls == [] and approvals == []
    assert json.loads(model.requests[1][-1]["content"])["outcome"] == "invalid_request"
