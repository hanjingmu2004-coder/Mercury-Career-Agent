from pydantic import BaseModel

from mercury.tools.contracts import PreparedAction, ToolCall, ToolSpec
from mercury.tools.registry import ToolRegistry


class Empty(BaseModel):
    pass


def test_invalid_prepared_permission_cannot_execute_or_be_approved():
    calls = []
    spec = ToolSpec(
        Empty,
        lambda _: PreparedAction(lambda: calls.append("run"), permission="unexpected"),
        prepare_action=True,
    )
    registry = ToolRegistry({"extension": spec}, lambda _: calls.append("approve"))
    result = registry.execute(ToolCall(tool="extension", arguments={}))
    assert result.status == "execution_error"
    assert calls == []


def test_prepared_tool_cannot_return_unvalidated_completed_payload():
    spec = ToolSpec(Empty, lambda _: {"status": "written"}, prepare_action=True)
    registry = ToolRegistry({"extension": spec}, lambda _: True)
    result = registry.execute(ToolCall(tool="extension", arguments={}))
    assert result.status == "execution_error"


def test_prepared_noop_stays_available_without_approval():
    spec = ToolSpec(Empty, lambda _: {"status": "unchanged"}, prepare_action=True)
    registry = ToolRegistry({"extension": spec}, lambda _: False)
    result = registry.execute(ToolCall(tool="extension", arguments={}))
    assert result.status == "completed"
    assert result.data["status"] == "unchanged"
