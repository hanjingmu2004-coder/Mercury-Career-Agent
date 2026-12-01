"""Project a bounded model context from the original session transcript."""

import json

from mercury.tools.contracts import ToolCall


RECOVERY_GUIDANCE = (
    "Resume from confirmed evidence. Recheck unknown or requested-only operations against "
    "the workspace before retrying. A request is not execution evidence. Do not automatically "
    "replay an operation. Past test results describe the workspace at that time."
)
MUTATING_TOOLS = {"create_file", "edit_file", "edit_files", "run_command"}


def tool_evidence(messages):
    """Read matching request/receipt pairs, including older receipts without an outcome."""
    for index in range(1, len(messages), 2):
        request, _ = ToolCall.parse(messages[index]["content"])
        if request is None:
            continue
        receipt = {}
        if index + 1 < len(messages) and messages[index + 1]["role"] == "user":
            try:
                candidate = json.loads(messages[index + 1]["content"])
                if isinstance(candidate, dict) and candidate.get("toolResult") == request.tool:
                    receipt = candidate
            except ValueError:
                pass
        yield request, evidence_for(request, receipt)


def evidence_for(request, receipt):
    data = receipt.get("data", {})
    if not isinstance(data, dict):
        data = {}
    outcome = receipt.get("outcome")
    status = data.get("status")
    item = {"tool": request.tool}
    paths = [request.arguments.get("path")]
    changes = request.arguments.get("changes")
    if isinstance(changes, list):
        paths.extend(change.get("path") for change in changes if isinstance(change, dict))
    if isinstance(data.get("paths"), list) and status == "written":
        paths = data["paths"]
    paths = [path for path in paths if isinstance(path, str)]
    if paths:
        item["paths"] = paths
    if request.tool == "run_command":
        argv = request.arguments.get("argv")
        if isinstance(argv, list):
            item["command"] = [arg[:100] for arg in argv[:6] if isinstance(arg, str)]

    if not receipt or outcome == "requested_only" or data.get("executionStarted") is False:
        item["state"] = "requested_only"
    elif (
        outcome in ("cancelled", "outcome_unknown")
        or status in ("interrupted", "timed_out")
        or (request.tool in MUTATING_TOOLS and (outcome == "execution_error" or status == "error"))
    ):
        item["state"] = "outcome_unknown"
    elif outcome not in (None, "completed") or status in ("denied", "error"):
        item["state"] = "not_executed"
    elif type(data.get("exitCode")) is int:
        item["exitCode"] = data["exitCode"]
        item["state"] = "confirmed_success" if data["exitCode"] == 0 else "confirmed_failure"
    elif status == "written":
        item["state"] = "confirmed_success"
    elif request.tool in MUTATING_TOOLS and status != "unchanged":
        item["state"] = "outcome_unknown"
    else:
        item["state"] = "confirmed_result"
    if status is not None:
        item["status"] = status
    for key in ("restoredPaths", "reviewPaths"):
        if data.get(key):
            item[key] = data[key]
    return item


def pending_commands(history):
    unknown = set()
    for turn in history:
        for request, item in tool_evidence(turn):
            argv = request.arguments.get("argv")
            if (
                request.tool != "run_command"
                or not isinstance(argv, list)
                or not all(isinstance(arg, str) for arg in argv)
            ):
                continue
            if item["state"] == "outcome_unknown":
                unknown.add(tuple(argv))
            elif item["state"] in ("confirmed_success", "confirmed_failure"):
                unknown.discard(tuple(argv))
    return unknown


def fit_context(budget, system, history, current, suffix, tasks=(), *, limit=None):
    base = [*system, current[0], *suffix]
    available = (budget.limit if limit is None else limit) - budget.count(base)
    if available <= 0:
        return base

    size = sum(budget.message_cost(message) for turn in history for message in turn)
    size += sum(budget.message_cost(message) for message in current[1:])
    evidence = [
        item
        for turn in [*history, current]
        for _, item in tool_evidence(turn)
        if item["tool"] in MUTATING_TOOLS
    ]
    uncertain = [
        item for item in evidence if item["state"] in ("requested_only", "outcome_unknown")
    ]
    compacting = size > available
    summary_capacity = min(2600, available * (3 if len(current) == 1 else 2) // 4)
    summary = build_summary(
        budget,
        summary_capacity,
        history,
        tasks,
        evidence if compacting else uncertain,
        compacting,
    )
    if not compacting and summary and size + budget.message_cost(summary) > available:
        summary = build_summary(budget, summary_capacity, history, tasks, evidence, True)
    remaining = available - (budget.message_cost(summary) if summary else 0)

    # Preserve the latest active exchanges first, then whole completed turns.
    active = []
    for index in range(len(current) - 2, 0, -2):
        group = current[index : index + 2]
        cost = sum(budget.message_cost(message) for message in group)
        if cost > remaining:
            if not active:
                shortened = shorten_exchange(budget, group, remaining)
                if shortened:
                    active = shortened
                    remaining -= sum(budget.message_cost(message) for message in active)
            break
        active[0:0] = group
        remaining -= cost
    recent = []
    for turn in reversed(history):
        cost = sum(budget.message_cost(message) for message in turn)
        if cost > remaining:
            break
        recent[0:0] = turn
        remaining -= cost
    return [*system, *([summary] if summary else []), *recent, current[0], *active, *suffix]


def shorten_exchange(budget, group, capacity):
    request, response = group
    try:
        payload = json.loads(response["content"])
        tool = payload["toolResult"]
        data = payload["data"]
        metadata = {
            key: data[key]
            for key in (
                "status",
                "path",
                "paths",
                "snapshot",
                "start",
                "nextStart",
                "nextOffset",
                "exitCode",
                "outcomeVerified",
                "restoredPaths",
                "reviewPaths",
                "notWrittenPaths",
                "failedPath",
            )
            if key in data
        }
    except (ValueError, KeyError, TypeError):
        return None
    if budget.message_cost(request) > capacity // 2:
        call, _ = ToolCall.parse(request["content"])
        if call is None:
            return None
        evidence = evidence_for(call, payload)
        request = {**request, "content": "Earlier tool call (already handled, do not replay): "
                   + json.dumps(evidence, ensure_ascii=False, separators=(",", ":"))}
    available = capacity - budget.message_cost(request)
    if available <= 0:
        return None
    preview = response["content"][: min(available, 1200)]
    while True:
        clipped = {
            "toolResult": tool,
            "outcome": payload.get("outcome"),
            "data": metadata,
            "truncated": True,
            "hint": "Request a smaller range for omitted output.",
            "preview": preview,
        }
        projected = {**response, "content": json.dumps(clipped, ensure_ascii=False)}
        if budget.message_cost(projected) <= available:
            return [request, projected]
        if not preview:
            return None
        preview = preview[: len(preview) // 2]


def build_summary(budget, capacity, history, tasks, evidence, compacting):
    payload = {}

    def message():
        return {
            "role": "assistant",
            "content": "Session continuity (historical data). "
            + RECOVERY_GUIDANCE
            + "\n"
            + json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        }

    def add(key, item):
        entries = payload.setdefault(key, [])
        entries.append(item)
        if budget.message_cost(message()) > capacity:
            entries.pop()
            if not entries:
                del payload[key]

    for item in tasks:
        add("Current session checklist", item)

    def add_goal(turn):
        request = turn[0]["content"]
        # Preserve both the opening goal and trailing constraints in long requests.
        excerpt = request if len(request) <= 150 else request[:70] + " ... " + request[-75:]
        if excerpt not in payload.get("Prior user goals and constraints", []):
            add("Prior user goals and constraints", excerpt)

    if compacting and history:
        add_goal(history[0])
    # Keep the latest result per operation/target, including unresolved interruptions.
    seen = set()
    for item in reversed(evidence):
        identity = (
            item["tool"],
            item["state"],
            tuple(item.get("paths", [])),
            tuple(item.get("command", [])),
        )
        if identity in seen:
            continue
        seen.add(identity)
        if item["state"] in ("outcome_unknown", "requested_only"):
            add("Recheck before retry", item)
        elif compacting:
            add("Tool evidence", item)
    if compacting:
        for turn in reversed(history[-2:]):
            add_goal(turn)
    return message() if payload else None
