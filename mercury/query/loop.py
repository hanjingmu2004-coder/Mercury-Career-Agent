"""Project model context and drive the model/tool loop for one turn."""

import json
import re

from mercury.context.compaction import fit_context
from mercury.execution.runtime import HarnessError, ModelOutputLimit
from mercury.tools.contracts import DSML_OPEN, ToolCall, ToolResult

FILE_CHANGES = {"create_file", "edit_file", "edit_files"}
BLOCKED = {"approval_denied", "policy_denied", "hook_blocked"}
VERIFY_REQUEST = re.compile(r"测试|验证|验收|\b(?:test|verify|validate|lint|typecheck)\b", re.I)
VERIFY_COMMAND = re.compile(r"test|check|lint|validate|verify|build", re.I)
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


def run_query(
    *, model, system, history, current, scope, get_tasks, max_steps, on_text, checkpoint, dispatch,
    check_cancelled=None, plan_only=True,
):
    task = current[0]["content"]
    implementation = not plan_only and implementation_request(task)
    launching = not plan_only and local_run_request(task)
    launched = False
    needs_verification = implementation and bool(VERIFY_REQUEST.search(task))
    changed = verified = tracks_checklist = blocked = False
    retries = {}
    redirect = ""
    shortened_requests = 0
    for step in range(max_steps + 1):
        if check_cancelled:
            check_cancelled()
        instruction = (
            [{"role": "system", "content": "Tool budget exhausted. Summarize progress now."}]
            if step == max_steps
            else []
        )
        if redirect and step < max_steps:
            instruction = [{"role": "system", "content": (
                f"{redirect} Continue now with one complete tool request. "
                "Use the existing project stack. If blocked, name the blocker."
            )}]
        redirect = ""
        messages = fit_context(
            model.budget,
            [
                system,
                *scope.messages(
                    model.budget.limit - model.budget.count([system, current[0], *instruction])
                ),
            ],
            history,
            current,
            instruction,
            get_tasks(),
        )
        try:
            response = complete_response(model, messages, on_text, check_cancelled)
        except ModelOutputLimit:
            if shortened_requests >= 2 or step == max_steps:
                raise
            shortened_requests += 1
            redirect = (
                "The last tool request was cut off and did not execute. Keep each tool call small. "
                "For a large new file, create a valid starter with a unique insertion marker, "
                "then use successive small edit_file calls. For existing files, edit a small range. "
                "Preserve the requested file and behavior."
            )
            continue
        if check_cancelled:
            check_cancelled()
        if not response:
            raise HarnessError("Configure an Ollama or Chat Completions model.", 503)
        request, result = ToolCall.parse(response)
        outstanding = []
        if implementation and not blocked:
            if not changed:
                outstanding.append("No file change or no-op edit was confirmed.")
            if needs_verification and not verified:
                outstanding.append("The requested verification has no successful tool receipt.")
            if tracks_checklist and any(item["status"] != "done" for item in get_tasks()):
                outstanding.append("The current checklist still has unfinished items.")
        if launching and not launched and not blocked:
            outstanding.append(
                "No launch was confirmed. Open the requested preview, run the actual entry point, "
                "or check the local service. Version, inspection and syntax checks do not count."
            )
        if request is None and result is None and outstanding:
            reason = " ".join(outstanding)
            if retries.get(reason, 0) < 2 and step < max_steps:
                retries[reason] = retries.get(reason, 0) + 1
                redirect = reason
                continue
        if (request is None and result is None) or step == max_steps:
            answer = (
                response
                if request is None and result is None
                else ("Tool budget exhausted. Review the workspace before continuing.")
            )
            if outstanding:
                stop = "Step budget reached." if step == max_steps else "No further progress after automatic retries."
                summary = f"Incomplete — {stop} {' '.join(outstanding)}"
                answer = summary if launching and not launched else f"{summary}\n\n{answer}"
            elif launching and blocked and not launched:
                answer = "Blocked — the launch or readiness check was denied. No launch was confirmed."
            current.append({"role": "assistant", "content": answer})
            if blocked:
                return answer, "blocked"
            return answer, "incomplete" if outstanding or request is not None or result is not None else "completed"

        recorded = response
        if request is None:
            recorded = "[Malformed tool request]"
        elif DSML_OPEN in response:
            recorded = request.model_dump_json()
        current.append({"role": "assistant", "content": recorded})
        trace = None
        if request is not None:
            result, trace = dispatch(request)
            if request.tool in FILE_CHANGES and result.status == "completed":
                if result.data.get("status") in {"written", "unchanged"}:
                    changed = True
                if result.data.get("status") == "written":
                    verified = False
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
            verification = (
                request.tool == "run_command" and isinstance(argv, list)
                and any(VERIFY_COMMAND.search(str(arg)) for arg in argv[:3])
            )
            if verification:
                verified = changed and result.status == "completed" and result.data.get("exitCode") == 0
            if request.tool in FILE_CHANGES or verification or (launching and launch_tool):
                blocked |= result.status in BLOCKED
        current.append({"role": "user", "content": tool_result_content(result)})
        if checkpoint is not None:
            checkpoint(current)
        if trace is not None and trace.executed:
            trace.after(result.status)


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
