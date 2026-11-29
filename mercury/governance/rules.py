"""Built-in deterministic policies for the lifecycle hook points."""

from pydantic import ValidationError
from mercury.execution.runtime import HarnessError
from mercury.governance.hooks import Hook, Phase
from mercury.governance.policy import record, require_approval
from mercury.verification.checks import verify_tool_result, verify_snapshot


def install_rules(engine, hub):
    store = engine.store

    def add(name, phase, handler, description, priority=100, gate=True):
        engine.register(Hook(name, phase, handler, description, priority, gate))

    def input_guard(ctx):
        text = ctx.payload.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 8000 or "\x00" in text:
            raise HarnessError("Invalid or oversized prompt.", 422)

    def plan_guard(ctx):
        if "proposal" in ctx.payload:
            proposal = ctx.payload["proposal"]
            if proposal and proposal.get("action") not in hub.specs:
                raise HarnessError("Plan proposes an unregistered action.", 403)
            return
        plan = ctx.payload["plan"]
        steps = plan["steps"]
        ids = {s["id"] for s in steps}
        if not steps or len(steps) > 16 or len(ids) != len(steps):
            raise HarnessError("Invalid plan size or duplicate evidence.", 422)
        seen = set()
        for step in steps:
            tool = step["tool"]
            if tool != "human.submission" and tool not in hub.specs:
                raise HarnessError("Plan contains an unregistered action.", 403)
            if not set(step["dependsOn"]) <= seen:
                raise HarnessError("Plan dependencies must point to earlier evidence.", 422)
            for value in step["arguments"].values():
                if isinstance(value, dict) and (
                    set(value) != {"$evidence"} or value["$evidence"] not in step["dependsOn"]
                ):
                    raise HarnessError("Unbound evidence reference.", 422)
            seen.add(step["id"])

    def approval_guard(ctx):
        require_approval(ctx.payload.get("confirmed"))

    def tool_guard(ctx):
        hub.check(ctx.user_id, ctx.operation)
        tool = hub.tools.registry[ctx.operation]
        try:
            args = tool.schema.model_validate(ctx.payload["arguments"]).model_dump()
        except ValidationError as exc:
            raise HarnessError("Invalid tool arguments.", 422) from exc
        state = store.read(ctx.user_id)
        for field, collection in (
            ("resumeId", "resumes"),
            ("jobId", "jobs"),
            ("applicationId", "applications"),
            ("draftId", "formDrafts"),
        ):
            if args.get(field):
                record(state, collection, args[field])

    def verify_result(ctx):
        verify_tool_result(
            store.read(ctx.user_id), ctx.operation, ctx.payload["result"], ctx.payload["arguments"]
        )

    def information_flow(ctx):
        data = ctx.payload["result"].get("data", {})
        if ctx.operation in ("web.search", "web.page.read") and data.get("untrusted") is not True:
            raise HarnessError("External content missing untrusted provenance.", 409)
        if (
            ctx.operation in ("web.form.prepare", "web.form.fill")
            and data.get("externalSubmitted") is not False
        ):
            raise HarnessError("External submission is not a permitted tool result.", 409)

    def context_guard(ctx):
        context = ctx.payload.get("context")
        if context is None:
            return
        if any(m.get("role") not in ("user", "assistant") for m in context["shortTerm"]):
            raise HarnessError("Invalid recalled conversation role.", 409)
        if not isinstance(context["longTerm"].get("facts"), list):
            raise HarnessError("Invalid long-term context.", 409)

    def response_guard(ctx):
        reply = ctx.payload["reply"]
        if not isinstance(reply.get("content"), str) or len(reply["content"]) > 50000:
            raise HarnessError("Invalid response content.", 502)
        proposal = reply.get("proposal")
        if proposal:
            tool = hub.tools.registry.get(proposal.get("action"))
            if not tool:
                raise HarnessError("Response proposes an unknown tool.", 409)
            try:
                tool.schema.model_validate(proposal["args"])
            except ValidationError as exc:
                raise HarnessError("Response proposes invalid parameters.", 422) from exc

    def human_guard(ctx):
        require_approval(ctx.payload.get("confirmed"))
        a = record(store.read(ctx.user_id), "applications", ctx.payload["applicationId"])
        verify_snapshot(store.read(ctx.user_id), a)
        if ctx.operation != "record_submission" and not a.get("submittedAt"):
            raise HarnessError("Manual submission must be recorded first.", 409)

    def memory_guard(ctx):
        require_approval(ctx.payload.get("confirmed"))
        if ctx.operation not in ("note", "revise", "forget"):
            raise HarnessError("Unknown memory mutation.", 403)

    def compact_guard(ctx):
        if ctx.payload.get("retained", 0) < 2:
            raise HarnessError("Compaction must preserve recent context.", 409)
        if ctx.operation == "context.pack" and ctx.payload.get("requiredPreserved") is not True:
            raise HarnessError("Required context cannot be removed.", 409)

    def observe(ctx):
        # The engine persists only the event metadata. No side effects or raw payload retention.
        return None

    add(
        "input.bounds",
        Phase.USER_PROMPT,
        input_guard,
        "Validate request size and text structure before reasoning.",
    )
    add("plan.goal", Phase.PRE_PLAN, input_guard, "Validate the goal before planning.")
    add(
        "plan.dependencies",
        Phase.POST_PLAN,
        plan_guard,
        "Validate bounded DAG, registered actions and evidence references.",
    )
    add(
        "context.roles",
        Phase.CONTEXT_LOADED,
        context_guard,
        "Validate context provenance boundaries.",
    )
    add(
        "compaction.retention",
        Phase.PRE_COMPACT,
        compact_guard,
        "Preserve the recent message window.",
    )
    add(
        "approval.explicit",
        Phase.PERMISSION,
        approval_guard,
        "Require an explicit approval; cannot grant itself.",
    )
    add(
        "tool.policy",
        Phase.PRE_TOOL,
        tool_guard,
        "Check registry, account policy, schema and owned references.",
    )
    add("tool.receipt", Phase.POST_TOOL, verify_result, "Verify persisted output and lineage.", 10)
    add(
        "tool.information_flow",
        Phase.POST_TOOL,
        information_flow,
        "Require untrusted web labels and no implicit submission.",
        20,
    )
    add(
        "response.contract",
        Phase.PRE_RESPONSE,
        response_guard,
        "Validate response and proposed tool contract.",
    )
    add(
        "memory.explicit",
        Phase.MEMORY_WRITE,
        memory_guard,
        "Require user confirmation for explicit long-term memory mutations.",
    )
    add(
        "submission.evidence",
        Phase.HUMAN_CHECKPOINT,
        human_guard,
        "Require approved, matching application snapshot.",
    )
    for phase, description in (
        (Phase.SESSION_START, "Record authenticated session start."),
        (Phase.SESSION_END, "Record authenticated session end."),
        (Phase.APPROVAL_REQUESTED, "Record a proposal awaiting user approval."),
        (Phase.POLICY_CHANGED, "Record a tool policy change."),
        (Phase.SKILL_ACTIVATED, "Record selected and version-pinned procedure."),
        (Phase.SKILL_POLICY_CHANGED, "Record a skill policy change."),
        (Phase.CAPABILITY_GRANTED, "Record scoped permission issuance."),
        (Phase.CAPABILITY_USED, "Record consumption of a scoped permission."),
        (Phase.CAPABILITY_REVOKED, "Record explicit permission revocation."),
        (Phase.POST_COMPACT, "Record compaction completion."),
        (Phase.TOOL_FAILURE, "Record failure without raw error data."),
        (Phase.REFLECTION, "Record plan feedback or replanning."),
        (Phase.STOP, "Record terminal lifecycle event."),
    ):
        add("audit." + phase.value, phase, observe, description, gate=False)
