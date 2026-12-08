"""Tool contracts shared by built-in tools, MCP, and the query loop."""

from dataclasses import dataclass, field
import json
import re
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

DSML_OPEN = "<｜｜DSML｜｜"
DSML_JSON = DSML_OPEN + "tool_calls>"
TOOL_OBJECT_LINE = re.compile(r'^\s*\{\s*"(?:tool|arguments)"\s*:', re.MULTILINE)
DSML_CALL = re.compile(
    r'<｜｜DSML｜｜ calls>\s*<｜｜DSML｜｜ invoke name="([\w.-]+)">\s*'
    r'(.*?)</｜｜DSML｜｜ invoke>\s*</｜｜DSML｜｜ calls>',
    re.DOTALL,
)
DSML_PARAMETER = re.compile(
    r'<｜｜DSML｜｜ parameter name="([\w.-]+)" string="(true|false)">(.*?)</｜｜DSML｜｜ parameter>',
    re.DOTALL,
)


def decode_dsml(text):
    match = DSML_CALL.fullmatch(text.strip())
    if not match:
        raise ValueError("Expected a complete single DSML tool call.")
    tool, parameters = match.groups()
    arguments = {}
    while parameters.strip():
        parameters = parameters.lstrip()
        parameter = DSML_PARAMETER.match(parameters)
        if not parameter:
            raise ValueError("Incomplete DSML parameter.")
        name, is_string, value = parameter.groups()
        if name in arguments or DSML_OPEN in value:
            raise ValueError("Ambiguous DSML parameter.")
        arguments[name] = value if is_string == "true" else json.loads(value)
        parameters = parameters[parameter.end():]
    return ToolCall(tool=tool, arguments=arguments)


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tool: str
    arguments: dict

    @classmethod
    def parse_batch(cls, response):
        """Parse one complete JSON batch or a legacy single request."""
        candidate = response.strip()
        if candidate.startswith(("```json", "```")) and candidate.endswith("```"):
            _, _, candidate = candidate.partition("\n")
            candidate = candidate[:-3].strip()
        if candidate.startswith(DSML_JSON):
            candidate = candidate.removeprefix(DSML_JSON).strip()

        # A batch is atomic: a malformed member invalidates the entire response.
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate JSON key.")
                result[key] = value
            return result

        def invalid_constant(value):
            raise ValueError("Invalid JSON constant.")

        try:
            decoded = json.loads(candidate, object_pairs_hook=unique_object, parse_constant=invalid_constant)
        except (ValueError, RecursionError):
            decoded = None
        if isinstance(decoded, dict) and "tool_calls" in decoded:
            calls = decoded["tool_calls"]
            if set(decoded) == {"tool_calls"} and isinstance(calls, list) and 0 < len(calls) <= 32:
                try:
                    return [cls.model_validate(call) for call in calls], None
                except (ValidationError, RecursionError):
                    pass
            return None, ToolResult.error(
                "<request>", "invalid_request", "Expected a complete tool_calls array of 1 to 32 valid requests."
            )
        if candidate.startswith("{") and re.search(r'"tool_calls"\s*:', candidate):
            return None, ToolResult.error(
                "<request>", "invalid_request", "Expected a complete tool_calls array of 1 to 32 valid requests."
            )
        call, error = cls.parse(response)
        return ([call] if call is not None else None), error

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
            if DSML_OPEN in candidate:
                try:
                    encoded = candidate[candidate.index(DSML_OPEN):]
                    if encoded.startswith(DSML_JSON):
                        return cls.model_validate_json(encoded.removeprefix(DSML_JSON).strip()), None
                    return decode_dsml(encoded), None
                except (ValueError, RecursionError):
                    pass
            if DSML_OPEN in candidate or TOOL_OBJECT_LINE.search(candidate) or (
                candidate.startswith("{") and any(
                    key in candidate for key in ('"tool"', '"arguments"')
                )
            ):
                return None, ToolResult.error(
                    "<request>",
                    "invalid_request",
                    'Send one complete {"tool": ..., "arguments": {...}} object with no surrounding prose.',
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
    "inspection_limit",
    "verification_required",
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
    concurrency_safe: bool = False
