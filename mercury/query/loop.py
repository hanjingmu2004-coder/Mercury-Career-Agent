"""Project model context and drive the model/tool loop for one turn."""

import json
from dataclasses import dataclass, field
from itertools import count
import re

from mercury.context.compaction import fit_context
from mercury.execution.runtime import HarnessError, IncompleteModelResponse, ModelContextLimit, ModelOutputLimit
from mercury.query.progress import ProgressHook
from mercury.query.verification import verification_command
from mercury.tools.contracts import DSML_OPEN, ToolCall, ToolResult

PROTOCOL_ERRORS = {"invalid_request", "invalid_arguments", "unknown_tool"}
INSPECTION_TOOLS = {"list_files", "search", "read_file", "git_diff"}
ENVELOPE_TOOLS = INSPECTION_TOOLS | {"create_file", "edit_file", "edit_files", "run_command", "update_tasks"}

FILE_CHANGES = {"create_file", "edit_file", "edit_files"}
BLOCKED = {"approval_denied", "policy_denied", "hook_blocked"}
VERIFY_REQUEST = re.compile(r"测试|验证|验收|\b(?:test|verify|validate|lint|typecheck)\b", re.I)
VERIFY_COMMAND = re.compile(r"test|check|lint|validate|verify|build", re.I)
CONTEXT_STOP = re.compile(
    r"上下文(?:窗口|预算)?(?:已|即将)?(?:耗尽|不足|超限)|"
    r"\bcontext (?:window|budget) (?:is |was )?(?:exhausted|full)\b", re.I,
)
LOCAL_RUN = re.compile(
    r"本地跑起来|本地运行|本地启动|预览$|(?:预览|打开).{0,24}(?:游戏|页面|浏览器|\.html)|"
    r"\b(?:preview|open|run|start|launch)\b.{0,40}(?:locally|\.html|browser|local server)",
    re.I,
)


def local_run_request(task):
    task = task.strip()
    return bool(LOCAL_RUN.search(task)) and not re.match(
        r"^(?:请\s*)?(?:如何|怎么|怎样|告诉我(?:如何|怎么)|how\s+(?:to|do|can)\b)",
        task, re.I,
    )


def launch_command(argv):
    if not isinstance(argv, list) or len(argv) < 2 or not all(isinstance(arg, str) for arg in argv):
        return None
    executable = re.split(r"[/\\]", argv[0])[-1].lower().removesuffix(".exe").removesuffix(".cmd")
    if executable in {"npm", "pnpm", "yarn", "bun"}:
        starts_service = argv[1] == "start" or (
            len(argv) > 2 and argv[1] == "run" and argv[2] in {"start", "dev", "serve", "preview"}
        )
        return "service" if starts_service else None
    if executable not in {"python", "python3", "py", "node", "ruby", "php", "dotnet"}:
        return None
    entry = argv[2] if argv[1] == "-m" and len(argv) > 2 and executable in {"python", "python3", "py"} else argv[1]
    if entry in {"http.server", "uvicorn", "flask", "gunicorn"}:
        return "service"
    if entry.startswith("-") or entry in {"pip", "ensurepip"} or VERIFY_COMMAND.search(re.split(r"[/\\]", entry)[-1]):
        return None
    return "entry"


def implementation_request(task):
    text = task.strip()
    if re.search(
        r"只(?:需要|要)?(?:给|列|写)?(?:个|一个)?计划|不要.{0,5}(?:写入|改动|修改)|"
        r"\b(?:plan only|read.only|do not (?:write|edit|modify)|"
        r"(?:write|create) (?:an? )?(?:explanation|plan|summary))\b",
        text, re.I,
    ):
        return False
    return bool(re.match(
        r"^(?:请(?:帮我)?|帮我)?\s*(?:做一个|生成一个|创建|实现|修复|新增|修改|重构|"
        r"写一个|继续[^\n]{0,40}(?:创建|实现|修复|修改)|"
        r"(?:build|create|implement|fix|add|edit|refactor|write)\s+\S)", text, re.I
    ))


@dataclass
class QueryState:
    """Mutable state scoped to a single agent turn."""

    context_limit: int
    retries: dict[str, int] = field(default_factory=dict)
    redirect: str = ""
    context_retries: int = 0
    shortened_requests: int = 0
    recovering_connection: bool = False
    connection_retried: bool = False
    fallback_attempted: bool = False
    repair_pending: bool = False
    repair_attempted: bool = False
    tool_steps: int = 0
    protocol_errors: int = 0
    inspection_steps: int = 0


def run_query(
    *, model, system, history, current, scope, get_tasks, max_steps, on_text, checkpoint, dispatch,
    check_cancelled=None, plan_only=True, on_progress=None, on_tool_result=None, spec_task=False,
    get_verification=None, dispatch_reads=None,
):
    task = current[0]["content"]
    implementation = not plan_only and (spec_task or implementation_request(task))
    launching = not plan_only and local_run_request(task)
    launched = False
    needs_verification = implementation and (spec_task or bool(VERIFY_REQUEST.search(task)))
    changed = verified = tracks_checklist = blocked = False
    unresolved_change = False
    verification_failed = False
    repair_request = getattr(model, "repair_tool_request", None) if max_steps is None else None
    state = QueryState(context_limit=model.budget.limit)
    progress = ProgressHook()
    for step in count():
        stalled = progress.stalled >= progress.limit
        finalizable = spec_task and verified and not blocked and not unresolved_change
        if check_cancelled:
            check_cancelled()
        step_limit = max_steps is not None and state.tool_steps >= max_steps
        repairing = bool(
            repair_request and not state.repair_attempted and not blocked and not finalizable and not step_limit
            and (state.repair_pending or (stalled and implementation and not verified))
        )
        stop_reason = (
            "Tool request repair limit reached." if stalled and state.protocol_errors >= progress.limit else
            "No new tool evidence after repeated attempts." if stalled else
            "Tool step budget reached." if step_limit else ""
        )
        if repairing:
            state.repair_attempted = True
            stop_reason = ""
        instruction = (
            [{"role": "system", "content": f"{stop_reason} Summarize confirmed progress. Do not request another tool."}]
            if stop_reason
            else []
        )
        if state.redirect and not stop_reason:
            instruction = [{"role": "system", "content": (
                f"{state.redirect} Continue now with one complete tool request. "
                "Use the existing project stack. If blocked, name the blocker."
            )}]
        if progress.verification_focus and not repairing and not stop_reason:
            instruction.append({"role": "system", "content": (
                "Verification phase for the selected specification task. Use the confirmed implementation "
                "and project configuration. Request the next relevant test, build, or type check with "
                "run_command now. Pass the verification executable and arguments directly; "
                "directory listings, version checks and shell fallback commands are not verification. "
                "If an in-scope edit is still required, request that edit first. "
                "Do not repeat inspection or update the project-wide checklist. If verification cannot "
                "be run, name the exact blocker. Do not claim success without a receipt."
            )})
        if finalizable and not stop_reason:
            instruction.insert(0, {"role": "system", "content": (
                "The selected task has a successful verification receipt in this turn. "
                "Summarize the confirmed results and finish. Only make another tool request "
                "if a specific acceptance condition still needs evidence. "
                "Do not restart discovery or disregard the existing receipt."
            )})
        if repairing:
            instruction.append({"role": "system", "content": (
                'Recover the current task with one complete JSON action, for example '
                '{"tool":"read_file","arguments":{"path":"actual/file"}}. '
                "Use the exact schema. Do not put another tool or arguments object inside arguments. "
                "Use confirmed evidence and choose the next necessary operation. If the requested implementation "
                "is missing, request an edit before testing; if it exists, request relevant verification. "
                'If you cannot proceed, return {"blocked":"the specific missing prerequisite"}.'
            )})
        if on_progress:
            on_progress("repair" if repairing else "finalize" if finalizable and not stop_reason else
                        "verify" if progress.verification_focus and not stop_reason else
                        "retry" if state.redirect else "model", step + 1)
        state.redirect = ""
        required = model.budget.count([system, current[0], *instruction])
        messages = fit_context(
            model.budget,
            [
                system,
                *scope.messages(
                    state.context_limit - required
                ),
            ],
            history,
            current,
            instruction,
            get_tasks(),
            limit=state.context_limit,
        )
        try:
            response = (repair_request(messages) if repairing else
                        complete_response(model, messages, None if state.recovering_connection else on_text, check_cancelled))
            state.recovering_connection = False
        except ModelContextLimit:
            sent = model.budget.count(messages)
            next_limit = max(required + 256, sent * 3 // 4)
            if state.context_retries >= 2 or stop_reason or next_limit >= sent:
                raise
            state.context_limit = next_limit
            state.context_retries += 1
            state.redirect = (
                "The previous model request exceeded its context window. Use compacted receipts "
                "and continue from the latest unfinished item. Recheck only missing evidence."
            )
            if on_progress:
                on_progress("compact", step + 1)
            continue
        except ModelOutputLimit:
            if state.shortened_requests >= 2 or stop_reason:
                raise
            state.shortened_requests += 1
            state.redirect = (
                "The last tool request was cut off and did not execute. Keep each tool call small. "
                "For a large new file, create a valid starter with a unique insertion marker, "
                "then use successive small edit_file calls. For existing files, edit a small range. "
                "Preserve the requested file and behavior."
            )
            continue
        except IncompleteModelResponse:
            if not spec_task or not verified or blocked or state.connection_retried or stop_reason:
                raise
            state.connection_retried = state.recovering_connection = True
            state.redirect = (
                "The model connection ended after successful verification. Use the existing tool receipts, "
                "do not repeat finished operations, and provide a final summary if the selected task is complete."
            )
            if check_cancelled:
                check_cancelled()
            continue
        if check_cancelled:
            check_cancelled()
        if not response:
            if repairing:
                progress.stalled += 1
                continue
            raise HarnessError("Configure an Ollama or Chat Completions model.", 503)
        requests, result = ToolCall.parse_batch(response)
        if requests and len(requests) > 1:
            if any(item.tool not in INSPECTION_TOOLS for item in requests):
                requests = None
                result = ToolResult.error(
                    "<request>", "invalid_request",
                    "Batch supports independent read-only tools. Send write and command requests individually.",
                )
            elif stop_reason or progress.verification_focus:
                requests = None
                result = ToolResult.error(
                    "<request>", "invalid_request",
                    "Read batch is unavailable while the task is stopping or awaiting verification.",
                )
            else:
                results = dispatch_reads(requests) if dispatch_reads else None
                for index, item in enumerate(requests):
                    if check_cancelled:
                        check_cancelled()
                    current.append({"role": "assistant", "content": item.model_dump_json()})
                    if results is None:
                        batch_result, trace = dispatch(item)
                    else:
                        batch_result, trace = results[index], None
                        if on_tool_result:
                            on_tool_result(batch_result)
                    if progress.observe(item, batch_result, inspection=True):
                        state.retries.clear()
                        state.repair_pending = state.repair_attempted = False
                    current.append({"role": "user", "content": tool_result_content(batch_result)})
                    if checkpoint:
                        checkpoint(current)
                    if trace is not None and trace.executed:
                        trace.after(batch_result.status)
                state.inspection_steps += len(requests)
                state.protocol_errors = 0
                continue
        request = requests[0] if requests else None
        if repairing and request is None:
            try:
                outcome = json.loads(response)
            except ValueError:
                outcome = None
            if isinstance(outcome, dict) and set(outcome) == {"blocked"} and isinstance(outcome["blocked"], str):
                answer = "未完成 — " + outcome["blocked"].strip()[:600]
                current.append({"role": "assistant", "content": answer})
                return answer, "incomplete"
            if result is None:
                result = ToolResult.error("<request>", "invalid_request", "Recovery requires one JSON tool action.")
        if (
            get_verification and changed and not unresolved_change and not repairing
            and not state.fallback_attempted and not verified and not blocked
            and (progress.verification_focus or stalled)
            and (max_steps is None or state.tool_steps < max_steps)
            and (request is None or request.tool in INSPECTION_TOOLS | {"update_tasks"})
        ):
            state.fallback_attempted = True
            fallback_request = get_verification()
            if fallback_request is not None:
                request, result = fallback_request, None
                response = request.model_dump_json()
                stalled, stop_reason = False, ""
                if on_progress:
                    on_progress("verify", step + 1)
        outstanding = []
        reported_context_stop = (request is None and result is None and (implementation or tracks_checklist)
                                 and not blocked and CONTEXT_STOP.search(response))
        if reported_context_stop and state.context_retries < 2 and not stop_reason:
            state.context_limit = min(state.context_limit, max(required + 256, model.budget.count(messages) * 3 // 4))
            state.context_retries += 1
            state.redirect = (
                "Continue this task from confirmed receipts and the current checklist. "
                "Do not stop based on a guessed context limit."
            )
            if on_progress:
                on_progress("compact", step + 1)
            continue
        if reported_context_stop:
            outstanding.append("The model did not resume after context recovery.")
        if implementation and not blocked:
            if not changed and not spec_task:
                outstanding.append("No file change or no-op edit was confirmed.")
            if needs_verification and not verified:
                outstanding.append("The requested verification has no successful tool receipt.")
            if spec_task and unresolved_change:
                outstanding.append("A requested file change did not complete.")
            if not spec_task and tracks_checklist and any(item["status"] != "done" for item in get_tasks()):
                outstanding.append("The current checklist still has unfinished items.")
        if launching and not launched and not blocked:
            outstanding.append(
                "No launch was confirmed. Open the requested preview, run the actual entry point, "
                "or check the local service. Version, inspection and syntax checks do not count."
            )
        if request is None and result is None and outstanding:
            reason = " ".join(outstanding)
            if state.retries.get(reason, 0) < 2 and not stop_reason:
                if spec_task and needs_verification and not verified and not verification_failed:
                    progress.focus_verification()
                state.retries[reason] = state.retries.get(reason, 0) + 1
                state.redirect = reason
                continue
        if (request is None and result is None) or stop_reason:
            answer = (
                response
                if request is None and result is None
                else f"{stop_reason} Review the workspace before continuing."
            )
            if outstanding or stalled:
                stop = stop_reason or "No further progress after automatic retries."
                summary = f"Incomplete — {stop} {' '.join(outstanding)}"
                answer = summary if launching and not launched else f"{summary}\n\n{answer}"
            elif launching and blocked and not launched:
                answer = "Blocked — the launch or readiness check was denied. No launch was confirmed."
            current.append({"role": "assistant", "content": answer})
            if blocked:
                return answer, "blocked"
            return answer, "incomplete" if outstanding or stalled or request is not None or result is not None else "completed"

        recorded = response
        if request is None:
            recorded = "[Malformed tool request]"
        else:
            normalized = normalize_tool_envelope(request)
            if normalized is not request or DSML_OPEN in response:
                recorded = normalized.model_dump_json()
            request = normalized
        current.append({"role": "assistant", "content": recorded})
        trace = None
        if request is not None:
            verification = request.tool == "run_command" and verification_command(request.arguments.get("argv"))
            repeated_inspection = not repairing and request.tool in INSPECTION_TOOLS | {"update_tasks"}
            unrelated_command = request.tool == "run_command" and not verification
            if progress.verification_focus and (repeated_inspection or unrelated_command):
                result = ToolResult.error(
                    request.tool, "verification_required",
                    "Use existing evidence. Apply the pending edit, or run a direct test, build, or type check. "
                    "Pass the program and arguments separately; do not wrap verification in an output pipeline.",
                )
                if on_tool_result:
                    on_tool_result(result)
            else:
                result, trace = dispatch(request)
            if request.tool in FILE_CHANGES:
                written = result.status == "completed" and result.data.get("status") == "written"
                unchanged = result.status == "completed" and result.data.get("status") == "unchanged"
                unresolved_change = not (written or unchanged)
                changed |= written or unchanged
                if written:
                    verified = False
                    verification_failed = False
                    if spec_task and not progress.verification_focus:
                        state.redirect = "If the selected change is ready, run its verification before further inspection."
            if request.tool == "update_tasks" and result.status == "completed":
                tracks_checklist = True
            argv = request.arguments.get("argv")
            command_kind = launch_command(argv) if request.tool == "run_command" else None
            launch_tool = request.tool in {"open_html_preview", "check_local_service"} or command_kind
            if launching and launch_tool and result.status == "completed":
                launched |= (
                    result.data.get("status") in {"opened", "ready"}
                    or (command_kind == "entry" and result.data.get("exitCode") == 0)
                )
            if verification and result.status in {"completed", "execution_error"}:
                verified = result.status == "completed" and result.data.get("exitCode") == 0
                verification_failed = not verified
                progress.release_verification()
            if result.status == "scope_required":
                progress.release_verification()
            if request.tool in FILE_CHANGES or verification or (launching and launch_tool):
                blocked |= result.status in BLOCKED
        if result.status in PROTOCOL_ERRORS:
            state.protocol_errors += 1
            state.repair_pending |= result.status in {"invalid_request", "invalid_arguments"}
            result = ToolResult(result.name, result.status, {
                **result.data,
                "retryHint": (
                    "No tool executed. Send one complete JSON request with a registered tool name. "
                    "Put parameters directly inside arguments and follow the tool schema."
                ),
            })
        elif result.status != "verification_required":
            if result.status == "completed":
                state.protocol_errors = 0
            if implementation and request.tool in INSPECTION_TOOLS:
                state.inspection_steps += 1
                if not changed and state.inspection_steps in {4, 10}:
                    state.redirect = (
                        "Use the evidence already collected to make the smallest in-scope edit, "
                        "or read only the exact missing file or lines needed for that edit."
                    )
            else:
                state.tool_steps += 1
        inspection = request is not None and request.tool in INSPECTION_TOOLS
        new_evidence = progress.observe(request, result, inspection=inspection)
        if new_evidence:
            state.retries.clear()
            state.repair_pending = state.repair_attempted = False
        elif (
            spec_task and needs_verification and not verified and not verification_failed and not blocked
            and inspection and result.status == "completed"
        ):
            progress.focus_verification()
        current.append({"role": "user", "content": tool_result_content(result)})
        if checkpoint is not None:
            checkpoint(current)
        if trace is not None and trace.executed:
            trace.after(result.status)


def normalize_tool_envelope(request: ToolCall) -> ToolCall:
    """Unwrap one unambiguous duplicate envelope before normal validation and approval."""
    args = request.arguments
    if request.tool not in ENVELOPE_TOOLS or set(args) not in ({"arguments"}, {"tool", "arguments"}):
        return request
    inner = args["arguments"]
    if args.get("tool", request.tool) != request.tool or not isinstance(inner, dict):
        return request
    return request.model_copy(update={"arguments": inner})


def complete_response(model, messages, on_text, check_cancelled=None):
    if on_text is None:
        return model.complete(messages)

    pending = ""
    prose = False
    protocol = False

    def on_delta(delta):
        nonlocal pending, prose, protocol
        if check_cancelled:
            check_cancelled()
        if protocol:
            return
        pending += delta
        prefix = pending.lstrip()
        if prefix and prefix[0] not in "{`":
            prose = True
        if prose:
            if DSML_OPEN in pending:
                before, _, _ = pending.partition(DSML_OPEN)
                if before:
                    on_text(before)
                protocol = True
                pending = ""
                return
            # Retain only a possible split marker between stream chunks.
            keep = next((size for size in range(len(DSML_OPEN) - 1, 0, -1)
                         if pending.endswith(DSML_OPEN[:size])), 0)
            visible = pending[:-keep] if keep else pending
            if visible:
                on_text(visible)
            pending = pending[-keep:] if keep else ""

    return model.complete(messages, on_delta=on_delta)


def tool_result_content(result: ToolResult):
    content = json.dumps(result.payload(), ensure_ascii=False)
    return content.encode("utf-8", "backslashreplace").decode("utf-8")
