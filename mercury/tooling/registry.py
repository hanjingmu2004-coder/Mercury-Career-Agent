"""Typed workspace tool registration, authorization, and execution."""

from dataclasses import dataclass, field
import json
from subprocess import SubprocessError
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, ValidationError


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tool: str
    arguments: dict

    @classmethod
    def parse(cls, response):
        candidate = response.strip()
        if candidate.startswith(("\x60\x60\x60json", "\x60\x60\x60")) and candidate.endswith(
            "\x60\x60\x60"
        ):
            _, _, candidate = candidate.partition("\n")
            candidate = candidate[:-3].strip()
        try:
            return cls.model_validate_json(candidate), None
        except ValidationError:
            if candidate.startswith("{") and any(
                key in candidate for key in ('"tool"', '"arguments"')
            ):
                return None, ToolResult.error(
                    "<request>",
                    "invalid_request",
                    'Expected one complete {"tool": ..., "arguments": {...}} object.',
                )
            return None, None


ToolStatus = Literal[
    "completed",
    "invalid_request",
    "unknown_tool",
    "invalid_arguments",
    "mode_blocked",
    "policy_denied",
    "approval_denied",
    "hook_blocked",
    "scope_required",
    "execution_error",
    "cancelled",
]


@dataclass(frozen=True)
class ToolResult:
    name: str
    status: ToolStatus
    data: dict

    @classmethod
    def error(cls, name, status, message):
        return cls(name, status, {"status": "error", "message": message[:600]})

    def payload(self):
        return {"toolResult": self.name, "outcome": self.status, "data": self.data}


class ToolExecutionError(OSError):
    def __init__(self, message, data):
        super().__init__(message)
        self.data = {**data, "message": message}


@dataclass(frozen=True)
class PreparedAction:
    run: Callable[[], dict]
    permission: Literal["confirm", "allow", "deny"] = "confirm"
    preview: str | None = None
    denied_data: dict = field(default_factory=lambda: {"status": "denied"})


@dataclass(frozen=True)
class ToolSpec:
    schema: type[BaseModel] | dict
    handler: Callable[..., dict | PreparedAction]
    plan_allowed: bool = False
    prepare_action: bool = False
    validate: Callable[[dict], None] | None = None


def prompt_schema(value):
    if isinstance(value, list):
        return [prompt_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        key: (
            {name: prompt_schema(schema) for name, schema in item.items()}
            if key in ("properties", "$defs")
            else prompt_schema(item)
        )
        for key, item in value.items()
        if key not in ("title", "additionalProperties") and not (key == "default" and item is None)
    }


class ToolRegistry:
    def __init__(self, specs: dict[str, ToolSpec], approve: Callable[[str], bool]):
        self.specs = specs
        self.approve = approve

    def catalog(self, plan_only=False, external_budget=None):
        catalog = {}
        for name, spec in self.specs.items():
            if plan_only and not spec.plan_allowed:
                continue
            fields = (
                spec.schema
                if isinstance(spec.schema, dict)
                else prompt_schema(spec.schema.model_json_schema())
            )
            entry = {"description": spec.handler.__doc__, "input": fields}
            if isinstance(spec.schema, dict) and external_budget is not None:
                size = len(
                    json.dumps({name: entry}, ensure_ascii=False, separators=(",", ":")).encode(
                        "utf-8"
                    )
                )
                if size > external_budget:
                    continue
                external_budget -= size
            catalog[name] = entry
        return catalog

    def execute(
        self,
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
            result = self.dispatch(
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

    def dispatch(
        self,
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
        spec = self.specs.get(name)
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
            if isinstance(prepared, PreparedAction):
                if prepared.permission == "deny":
                    return ToolResult(name, "policy_denied", prepared.denied_data)
                must_confirm = prepared.permission == "confirm" or require_confirmation
                if must_confirm:
                    if not prepared.preview:
                        raise ValueError("Tool approval requires a preview.")
                    preview = prepared.preview
                    if require_confirmation:
                        preview = "Prior execution outcome is unknown. Confirm a retry.\n" + preview
                    if not self.approve(preview):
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
                        else (
                            "command_allowlist" if name == "run_command" else "tool_allowed_in_mode"
                        )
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
