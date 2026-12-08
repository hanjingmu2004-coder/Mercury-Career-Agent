"""Validate, authorize, execute, and audit a single tool call."""

import json
from subprocess import SubprocessError

from pydantic import ValidationError

from mercury.tools.contracts import PreparedAction, ToolCall, ToolExecutionError, ToolResult


def execute_tool(
    specs,
    approve,
    request: ToolCall,
    *,
    plan_only=False,
    on_tool=None,
    on_execute=None,
    require_confirmation=False,
    raise_errors=False,
    trace=None,
    check_scope=None,
):
    name = request.tool
    try:
        result = dispatch_tool(
            specs,
            approve,
            request,
            plan_only,
            on_tool,
            on_execute,
            require_confirmation,
            raise_errors,
            trace,
            check_scope,
        )
    except KeyboardInterrupt:
        if trace is not None:
            if not trace.allowed:
                trace.decision("cancelled", "interrupted_before_execution")
            trace.result("cancelled")
        raise
    if trace is not None:
        if not trace.allowed and result.status != "hook_blocked":
            trace.decision("denied", result.status)
        trace.result(result.status, result.data.get("status"))
    return result


def dispatch_tool(
    specs,
    approve,
    request,
    plan_only,
    on_tool,
    on_execute,
    require_confirmation,
    raise_errors,
    trace,
    check_scope,
):
    name = request.tool
    spec = specs.get(name)
    if spec is None:
        if raise_errors:
            raise ValueError("Unknown workspace tool.")
        return ToolResult.error(name, "unknown_tool", "Unknown workspace tool.")
    try:
        if spec.validate is not None:
            spec.validate(request.arguments)
            args = request.arguments
        else:
            args = spec.schema.model_validate(request.arguments)
    except ValidationError as exc:
        if raise_errors:
            raise
        details = exc.errors(include_input=False, include_context=False, include_url=False)
        return ToolResult.error(name, "invalid_arguments", json.dumps(details))
    except ValueError as exc:
        if raise_errors:
            raise
        return ToolResult.error(name, "invalid_arguments", str(exc))
    if plan_only and not spec.plan_allowed:
        return ToolResult.error(name, "mode_blocked", "Tool is unavailable in plan mode.")
    if on_tool is not None:
        on_tool(name)
    try:
        if check_scope is not None and (reason := check_scope(name, args)):
            return ToolResult.error(name, "scope_required", reason)
        prepared = (
            spec.handler(args)
            if spec.prepare_action
            else PreparedAction(lambda: spec.handler(args), permission="allow")
        )
        if spec.prepare_action and not isinstance(prepared, PreparedAction):
            if not isinstance(prepared, dict) or prepared.get("status") != "unchanged":
                raise ValueError("Prepared tool must return an action or an unchanged result.")
        if isinstance(prepared, PreparedAction):
            if prepared.permission not in {"allow", "confirm", "deny"}:
                raise ValueError("Prepared tool returned an invalid permission decision.")
            if prepared.permission == "deny":
                return ToolResult(name, "policy_denied", prepared.denied_data)
            must_confirm = prepared.permission == "confirm" or require_confirmation
            if must_confirm:
                if not prepared.preview:
                    raise ValueError("Tool approval requires a preview.")
                preview = prepared.preview
                if require_confirmation:
                    preview = "Prior execution outcome is unknown. Confirm a retry.\n" + preview
                if not approve(preview):
                    return ToolResult(name, "approval_denied", prepared.denied_data)
            if trace is not None:
                if reason := trace.before():
                    trace.decision("denied", "pre_tool_hook")
                    return ToolResult(
                        name, "hook_blocked", {**prepared.denied_data, "message": reason}
                    )
                reason = (
                    "user_confirmed"
                    if must_confirm
                    else ("command_allowlist" if name == "run_command" else "tool_allowed_in_mode")
                )
                trace.decision("allowed", reason)
            if spec.prepare_action and on_execute is not None:
                on_execute()
            if trace is not None:
                trace.executed = True
            prepared = prepared.run()
        elif trace is not None:
            trace.decision("allowed", "no_changes")
        return ToolResult(name, "completed", prepared)
    except ToolExecutionError as exc:
        if raise_errors:
            raise
        return ToolResult(name, "execution_error", exc.data)
    except (OSError, ValueError, RuntimeError, SubprocessError) as exc:
        if raise_errors:
            raise
        return ToolResult.error(name, "execution_error", str(exc))
