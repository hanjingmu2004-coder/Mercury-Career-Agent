"""Opt-in local hooks and metadata-only lifecycle diagnostics."""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


HookPhase = Literal["session_start", "pre_tool", "post_tool", "task_end"]


class Hook(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,60}$")
    event: HookPhase
    tool: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,60}$")
    action: Literal["deny", "command"]
    argv: list[str] = Field(default_factory=list, max_length=50)
    timeout: float = Field(default=5, gt=0, le=60)

    @model_validator(mode="after")
    def validate_action(self):
        if self.tool and self.event not in ("pre_tool", "post_tool"):
            raise ValueError("A tool filter requires a tool event.")
        if self.action == "deny":
            if self.event != "pre_tool" or self.argv:
                raise ValueError("A declarative deny must be a pre_tool hook without argv.")
        elif not self.argv or not self.argv[0] or any("\0" in arg for arg in self.argv):
            raise ValueError("A command hook requires an executable and valid argv.")
        return self


class HookConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    hooks: list[Hook] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({hook.id for hook in self.hooks}) != len(self.hooks):
            raise ValueError("Hook IDs must be unique.")
        return self


class Lifecycle:
    def __init__(self, workspace, plan_only, config, audit_path: Path | None, warn):
        self.workspace = workspace
        self.plan_only = plan_only
        self.hooks = config.hooks
        self.audit_path = audit_path
        self.warn = warn
        self.invocation = uuid4().hex
        self.sequence = 0
        if audit_path is not None:
            with audit_path.open("a", encoding="utf-8"):
                pass

    def record(self, event, status, **fields):
        self.sequence += 1
        entry = {
            "invocationId": self.invocation,
            "sequence": self.sequence,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "mode": "plan" if self.plan_only else "act",
            "status": status,
            **fields,
        }
        if self.audit_path is not None:
            try:
                with self.audit_path.open("a", encoding="utf-8", newline="\n") as stream:
                    stream.write(json.dumps(entry) + "\n")
            except OSError:
                self.audit_path = None
                self.warn("Could not write the lifecycle audit log.")
        return entry

    def emit(self, phase: HookPhase, status, *, invoke=True, **fields):
        event = self.record(phase, status, **fields)
        if not invoke:
            return None
        for hook in self.hooks:
            if hook.event != phase or (hook.tool and hook.tool != fields.get("tool")):
                continue
            try:
                outcome, code = self.run_hook(hook, event)
            except KeyboardInterrupt:
                self.record("hook_result", "cancelled", phase=phase, hook=hook.id, **fields)
                raise
            details = {} if code is None else {"exitCode": code}
            self.record("hook_result", outcome, phase=phase, hook=hook.id, **fields, **details)
            if outcome not in ("passed", "skipped_plan"):
                self.warn(f"Hook {hook.id} ({phase}): {outcome}.")
                if phase == "pre_tool":
                    return f"Hook {hook.id}: {outcome}."
        return None

    def run_hook(self, hook, event):
        if hook.action == "deny":
            return "denied", None
        if self.plan_only:
            return "skipped_plan", None
        decision = self.workspace.command_permission(hook.argv)
        if decision == "deny":
            return "policy_denied", None
        if decision == "confirm" and not self.workspace.registry.approve(
            f"Run configured hook {hook.id} ({hook.event}, timeout {hook.timeout:g}s)\n"
            + json.dumps(hook.argv, ensure_ascii=False)
        ):
            return "approval_denied", None
        # Forward only launch-related environment variables, and keep all hook output out
        # of the transcript, model context, and routine audit records.
        env = {
            key: value
            for key, value in os.environ.items()
            if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "PATHEXT", "TEMP", "TMP", "TMPDIR"}
        }
        try:
            result = subprocess.run(
                hook.argv,
                cwd=self.workspace.root,
                input=json.dumps(event).encode("utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                timeout=hook.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return "timed_out", None
        except OSError:
            return "failed_to_start", None
        if result.returncode == 0:
            return "passed", 0
        if result.returncode == 2 and hook.event == "pre_tool":
            return "denied", 2
        return "failed", result.returncode

    def tool_trace(self, task_id, name, known):
        return ToolTrace(self, task_id, name if known else "<unknown>", uuid4().hex)


@dataclass
class ToolTrace:
    lifecycle: Lifecycle
    task_id: str
    name: str
    call_id: str
    allowed: bool = False
    executed: bool = False

    def fields(self):
        return {"taskId": self.task_id, "tool": self.name, "callId": self.call_id}

    def decision(self, status, reason):
        self.allowed = status == "allowed"
        self.lifecycle.record("tool_decision", status, reason=reason, **self.fields())

    def before(self):
        return self.lifecycle.emit("pre_tool", "pending", **self.fields())

    def result(self, outcome, tool_status=None):
        fields = self.fields()
        if outcome == "cancelled":
            fields["reason"] = "user_interrupt"
        if isinstance(tool_status, str) and tool_status in {
            "finished",
            "timed_out",
            "written",
            "unchanged",
            "updated",
            "denied",
            "error",
            "interrupted",
            "not_applied",
            "partial",
            "rolled_back",
        }:
            fields["toolStatus"] = tool_status
        self.lifecycle.record("tool_result", outcome, **fields)

    def after(self, outcome):
        self.lifecycle.emit("post_tool", outcome, **self.fields())
