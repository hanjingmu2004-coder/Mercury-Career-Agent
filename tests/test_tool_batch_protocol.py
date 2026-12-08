"""Atomic parsing of complete multi-tool requests."""

import json

import pytest

from mercury.tools.contracts import ToolCall


def test_batch_parses_complete_request_and_legacy_single():
    calls = [{"tool": "read_file", "arguments": {"path": name}} for name in ("a.py", "b.py")]
    parsed, error = ToolCall.parse_batch(json.dumps({"tool_calls": calls}))
    assert error is None
    assert [request.arguments["path"] for request in parsed] == ["a.py", "b.py"]
    single, error = ToolCall.parse_batch(json.dumps(calls[0]))
    assert error is None and single == parsed[:1]


@pytest.mark.parametrize("response", [
    '{"tool_calls": [{"tool":"read_file","arguments":{"path":"a"}},',
    '{"tool_calls": [{"tool":"read_file","arguments":{"path":"a"}}, {"tool":"edit_file"}]}',
    '{"tool_calls": []}',
    '{"tool_calls": [{"tool":"read_file","arguments":{"path":"a"}}], "extra": 1}',
    '{"tool_calls": [{"tool":"read_file","arguments":{"path":"a","path":"b"}}]}',
    '{"tool_calls": [{"tool":"read_file","arguments":{"count":NaN}}]}',
])
def test_incomplete_or_ambiguous_batch_never_returns_a_partial_request(response):
    calls, error = ToolCall.parse_batch(response)
    assert calls is None and error.status == "invalid_request"


def test_prose_is_not_a_tool_request():
    assert ToolCall.parse_batch("Completed the review.") == (None, None)
