"""Typed synchronous lifecycle hooks. Only trusted, in-process handlers are registered."""

from dataclasses import dataclass, field
from enum import Enum
from time import monotonic
from typing import Callable, Mapping
from types import MappingProxyType
from fnmatch import fnmatchcase
from uuid import UUID
import logging

from mercury.execution.runtime import HarnessError, now, uid

log = logging.getLogger(__name__)


class Phase(str, Enum):
    SESSION_START = "SessionStart"
    SESSION_END = "SessionEnd"
    USER_PROMPT = "UserPromptSubmit"
    PRE_PLAN = "PrePlan"
    POST_PLAN = "PostPlan"
    CONTEXT_LOADED = "ContextLoaded"
    PRE_COMPACT = "PreCompact"
    POST_COMPACT = "PostCompact"
    PERMISSION = "PermissionRequest"
    APPROVAL_REQUESTED = "ApprovalRequested"
    POLICY_CHANGED = "ToolPolicyChanged"
    SKILL_ACTIVATED = "SkillActivated"
    SKILL_POLICY_CHANGED = "SkillPolicyChanged"
    CAPABILITY_GRANTED = "CapabilityGranted"
    CAPABILITY_USED = "CapabilityUsed"
    CAPABILITY_REVOKED = "CapabilityRevoked"
    PRE_TOOL = "PreToolUse"
    POST_TOOL = "PostToolUse"
    TOOL_FAILURE = "PostToolUseFailure"
    PRE_RESPONSE = "PreResponse"
    REFLECTION = "OnReflection"
    STOP = "Stop"
    MEMORY_WRITE = "PreMemoryWrite"
    HUMAN_CHECKPOINT = "HumanCheckpoint"


@dataclass(frozen=True)
class HookContext:
    user_id: str
    phase: Phase
    operation: str
    correlation_id: str = ""
    payload: Mapping = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class Hook:
    name: str
    phase: Phase
    handler: Callable[[HookContext], None]
    description: str
    priority: int = 100
    gate: bool = True
    matcher: str = "*"


class HookEngine:
    def __init__(self, store):
        self.store = store
        self._hooks = {}
        with store.connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS hook_audit (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL REFERENCES users(id),
                    at TEXT NOT NULL, event_id TEXT NOT NULL, phase TEXT NOT NULL,
                    hook TEXT NOT NULL, operation TEXT NOT NULL, correlation_id TEXT NOT NULL,
                    decision TEXT NOT NULL, duration_ms INTEGER NOT NULL, error_type TEXT
                );
                CREATE INDEX IF NOT EXISTS hook_audit_user ON hook_audit(user_id, seq);
            """
            )

    def register(self, hook):
        if hook.name in self._hooks:
            raise ValueError("Duplicate hook name")
        self._hooks[hook.name] = hook

    def catalog(self):
        return [
            {
                "name": h.name,
                "phase": h.phase.value,
                "description": h.description,
                "priority": h.priority,
                "matcher": h.matcher,
                "mode": "gate" if h.gate else "observer",
                "required": h.gate,
            }
            for h in sorted(self._hooks.values(), key=lambda h: (h.phase.value, h.priority, h.name))
        ]

    def inventory(self, user_id):
        with self.store.connect() as db:
            rows = db.execute(
                "SELECT at,event_id AS eventId,phase,hook,operation,correlation_id AS correlationId,"
                "decision,duration_ms AS durationMs,error_type AS errorType "
                "FROM hook_audit WHERE user_id=? ORDER BY seq DESC LIMIT 100",
                (user_id,),
            ).fetchall()
        return {"hooks": self.catalog(), "events": [dict(row) for row in rows]}

    def _audit(self, ctx, hook, event_id, decision, elapsed, error=None):
        # Never store arguments, prompts, credentials, or raw results in hook audit.
        with self.store.connect() as db:
            db.execute(
                "INSERT INTO hook_audit(user_id,at,event_id,phase,hook,operation,correlation_id,decision,duration_ms,error_type) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    ctx.user_id,
                    now(),
                    event_id,
                    ctx.phase.value,
                    hook.name,
                    ctx.operation,
                    ctx.correlation_id,
                    decision,
                    elapsed,
                    error,
                ),
            )
            db.execute(
                "DELETE FROM hook_audit WHERE user_id=? AND seq NOT IN "
                "(SELECT seq FROM hook_audit WHERE user_id=? ORDER BY seq DESC LIMIT 500)",
                (ctx.user_id, ctx.user_id),
            )

    def emit(self, user_id, phase, operation, correlation_id="", **payload):
        # IDs may come from requests. Never audit arbitrary caller-supplied strings.
        try:
            correlation_id = str(UUID(correlation_id)) if correlation_id else ""
        except (ValueError, TypeError, AttributeError):
            correlation_id = ""
        ctx = HookContext(user_id, phase, operation, correlation_id, MappingProxyType(payload))
        event_id = uid()
        for hook in sorted(self._hooks.values(), key=lambda h: (h.priority, h.name)):
            if hook.phase != phase or not fnmatchcase(operation, hook.matcher):
                continue
            start = monotonic()
            error = None
            decision = "allow" if hook.gate else "observed"
            try:
                hook.handler(ctx)
            except Exception as exc:
                error = exc
                decision = "deny" if isinstance(exc, HarnessError) and hook.gate else "error"
            try:
                self._audit(
                    ctx,
                    hook,
                    event_id,
                    decision,
                    round((monotonic() - start) * 1000),
                    type(error).__name__ if error else None,
                )
            except Exception:
                # A mandatory gate cannot silently proceed when its audit is unavailable.
                if hook.gate:
                    raise HarnessError("Governance audit unavailable.", 503)
                log.warning("Observer audit failed: %s", hook.name)
            if error and hook.gate:
                if isinstance(error, HarnessError):
                    raise error
                raise HarnessError("Governance hook failed.", 503) from error
            if error:
                log.warning("Observer failed: %s", hook.name)
