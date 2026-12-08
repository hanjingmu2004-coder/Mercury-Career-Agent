from threading import Barrier, get_ident

from pydantic import BaseModel, ConfigDict

from mercury.tools.contracts import PreparedAction, ToolCall, ToolSpec
from mercury.tools.registry import ToolRegistry


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str


def request(name, value):
    return ToolCall(tool=name, arguments={"value": value})


def test_batch_runs_adjacent_safe_reads_together_with_serial_barrier():
    barrier = Barrier(2, timeout=3)
    events = []

    def read(args):
        events.append("read-start-" + args.value)
        barrier.wait()
        events.append("read-end-" + args.value)
        return {"value": args.value}

    def write(args):
        events.append("prepare")
        return PreparedAction(lambda: events.append("write") or {"value": args.value}, preview="Approve write")

    registry = ToolRegistry({
        "read": ToolSpec(Input, read, plan_allowed=True, concurrency_safe=True),
        "write": ToolSpec(Input, write, prepare_action=True),
    }, lambda _: events.append("approved") or True)
    results = registry.execute_batch([request("read", "a"), request("read", "b"), request("write", "c")])
    assert [item.data["value"] for item in results] == ["a", "b", "c"]
    assert events.index("prepare") > events.index("read-end-a")
    assert events.index("prepare") > events.index("read-end-b")
    assert events[-2:] == ["approved", "write"]


def test_batch_preserves_permission_mode_and_rejects_invalid_arguments():
    called = []

    def write(args):
        return PreparedAction(lambda: called.append(args.value) or {}, preview="Approve write")

    registry = ToolRegistry({"write": ToolSpec(Input, write, prepare_action=True)}, lambda _: False)
    calls = [request("write", "a"), ToolCall(tool="write", arguments={"extra": 1})]
    assert [item.status for item in registry.execute_batch(calls)] == ["approval_denied", "invalid_arguments"]
    assert registry.execute_batch(calls[:1], plan_only=True)[0].status == "mode_blocked"
    assert called == []


def test_batch_result_callback_is_ordered_and_runs_on_caller_thread():
    barrier = Barrier(2, timeout=3)
    caller = get_ident()
    observed = []

    def read(args):
        barrier.wait()
        return {"value": args.value}

    registry = ToolRegistry({"read": ToolSpec(Input, read, plan_allowed=True, concurrency_safe=True)}, lambda _: False)
    results = registry.execute_batch(
        [request("read", "a"), request("read", "b")],
        on_result=lambda result: observed.append((result.data["value"], get_ident())),
    )
    assert observed == [("a", caller), ("b", caller)]
    assert [item.data["value"] for item in results] == ["a", "b"]
