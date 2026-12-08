"""Mercury's terminal entry point."""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unicodedata
from mercury.cli.ink_input import DraftTask, InkInput, SpecTask

from mercury.execution.config import Settings
from mercury.execution.runtime import HarnessError
from mercury.hooks.runtime import HookConfig, Lifecycle
from mercury.query.engine import CodingAgent
from mercury.services.dependency_sandbox import DependencySandbox
from mercury.services.sessions.store import Sessions
from mercury.tasks.manager import Subtasks
from mercury.skills.registry import discover_skills, select_named_skill, select_skill
from mercury.services.mcp.client import MCPServices, load_config as load_mcp_config
from mercury.services.models.adapter import ModelAdapter
from mercury.tools.workspace import CommandPolicy, Workspace


def display(text):
    # Prevent model text, filenames, and diff content from sending terminal control codes.
    return "".join(
        (
            char
            if char in "\n\t" or not unicodedata.category(char).startswith("C")
            else repr(char)[1:-1]
        )
        for char in text
    )


def approve(preview):
    print(display(preview), file=sys.stderr)
    if not sys.stdin.isatty():
        return False
    try:
        return input("Approve this operation? [y/N] ").strip().lower() in {"y", "yes"}
    except EOFError:
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description="Mercury Coding Agent")
    parser.add_argument("task", nargs="?", help="Run one task and exit")
    parser.add_argument("--workspace", type=Path, default=Path.cwd(), help="Local Git workspace")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--plan", dest="plan", action="store_true", help="Enable read-only tools")
    modes.add_argument("--act", dest="plan", action="store_false", help="Enable coding tools")
    parser.set_defaults(plan=None)
    storage = parser.add_mutually_exclusive_group()
    storage.add_argument("--resume", metavar="ID", help="Resume a session ID or latest")
    storage.add_argument("--sessions", action="store_true", help="List workspace sessions")
    storage.add_argument("--export-session", metavar="ID", help="Print the original session JSON")
    storage.add_argument("--list-skills", action="store_true", help="List local workspace skills")
    storage.add_argument("--no-save", action="store_true", help="Keep this session in memory")
    parser.add_argument("--stream", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument(
        "--dependency-sandbox", action=argparse.BooleanOptionalAction,
        default=os.getenv("MERCURY_DEPENDENCY_SANDBOX") == "1",
        help="Allow automatic wheel installs in a per-task WSL sandbox",
    )
    parser.add_argument("--ink", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--resume-if-present", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--command-policy", type=Path, help="Apply a trusted JSON command policy to this workspace"
    )
    parser.add_argument("--worktree", type=Path, help="Create a detached worktree at a new path")
    parser.add_argument("--skill", help="Load a local skill name or trusted SKILL.md path")
    parser.add_argument(
        "--scope", action="append", default=[], help="Include rules for a workspace directory"
    )
    parser.add_argument("--hooks", type=Path, help="Enable a trusted local JSON hook configuration")
    parser.add_argument("--audit-log", type=Path, help="Append metadata-only diagnostics as JSONL")
    parser.add_argument(
        "--mcp-config", type=Path, help="Enable explicitly configured local MCP services"
    )
    parser.add_argument(
        "--subtasks", action="store_true", help="Enable read-only subtask delegation"
    )
    parser.add_argument(
        "--write-subtasks",
        action="store_true",
        help="Enable approved writable Git worktree subtasks",
    )
    args = parser.parse_args(argv)
    ink_input = None

    def event(kind, **data):
        print("\x1e" + json.dumps({"kind": kind, **data}), flush=True)

    def approve_operation(preview):
        if not args.ink:
            return approve(preview)
        event("approval", text=display(preview))
        try:
            ink_input.check_cancelled()
            answer = ink_input.read(approval=True)
            ink_input.check_cancelled()
            return answer == "yes"
        except EOFError:
            return False

    if args.worktree and (args.sessions or args.resume or args.export_session or args.list_skills):
        parser.error("Use --workspace to list or resume sessions in an existing worktree.")
    mcp = MCPServices(warn=lambda message: print(display(message), file=sys.stderr))
    subtasks = None
    finish_subtasks = None
    dependency_sandbox = None
    try:
        policy = None
        if args.command_policy:
            policy = CommandPolicy.model_validate_json(Workspace.load(args.command_policy))
            if policy.allow_worktree_writes and (not args.worktree or args.plan is not False):
                raise ValueError("allow_worktree_writes requires --act and a new --worktree.")
        mcp_config = None
        if args.mcp_config:
            try:
                mcp_config = load_mcp_config(Workspace.load(args.mcp_config))
            except (ValueError, RecursionError) as exc:
                raise ValueError("Invalid MCP configuration.") from exc
        if args.hooks:
            try:
                hooks = HookConfig.model_validate_json(
                    Workspace.load(args.hooks).decode("utf-8-sig")
                )
            except ValueError as exc:
                raise ValueError("Invalid hook configuration. Check the hook JSON schema.") from exc
        else:
            hooks = HookConfig()
        if not (args.sessions or args.export_session or args.list_skills):
            settings = Settings.from_env()
            if not settings.model_configured:
                variable = "DEEPSEEK_API_KEY" if settings.llm_provider == "deepseek" else "MERCURY_LLM_API_KEY"
                raise ValueError(f"Set {variable} for the {settings.llm_provider} provider.")
        workspace = Workspace(args.workspace, approve_operation, command_policy=policy)
        subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=workspace.root,
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        if args.worktree:
            target = args.worktree.resolve()
            if target.exists() or args.worktree.is_symlink():
                raise ValueError("Choose a new path for the worktree.")
            result = subprocess.run(
                ["git", "worktree", "add", "--quiet", "--detach", "--", str(target), "HEAD"],
                cwd=workspace.root,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=60,
            )
            if result.returncode:
                raise ValueError(result.stderr.decode("utf-8", "replace").strip())
            workspace = Workspace(target, approve_operation, command_policy=policy, new_worktree=True)
            print(display(f"Worktree created at {target}"), file=sys.stderr)
        if args.list_skills:
            for name, item in sorted(discover_skills(workspace).items()):
                print(display(f"{name}\t{item.entry.relative_to(workspace.root).as_posix()}"))
            return 0
        skill = select_skill(workspace, args.skill) if args.skill else None
        scopes = [path for path in args.scope if path != "."]
        if len(scopes) > 8 or any(not workspace.path(path).is_dir() for path in scopes):
            raise ValueError("--scope accepts up to eight workspace-relative directories.")
        sessions = None
        if not args.no_save:
            location = os.getenv("MERCURY_SESSION_DB")
            path = Path(location).expanduser() if location else Path.home() / ".mercury/sessions.db"
            sessions = Sessions(path.resolve(), workspace.root)
        if args.sessions:
            for session_id, updated in sessions.list():
                print(f"{session_id}  {updated} UTC")
            return 0
        if args.export_session:
            _, _, original = sessions.read(args.export_session)
            print(json.dumps(original, indent=2))
            return 0
        session_id, revision, history, saved_plan, saved_subtasks = None, 0, [], False, []
        resume = args.resume
        if args.resume_if_present and sessions is not None and not resume:
            saved = sessions.list()
            resume = saved[0][0] if saved else None
        if resume:
            session_id, revision, history, saved_plan, workspace.tasks, saved_subtasks = (
                sessions.load(resume, include_subtasks=True)
            )
        plan = saved_plan if args.plan is None else args.plan
        if mcp_config is not None:
            mcp.connect(mcp_config, workspace, plan)
        if args.subtasks or args.write_subtasks:
            subtasks = Subtasks(workspace, settings)
            subtasks.register(writable=args.write_subtasks)
            subtasks.restore(saved_subtasks)
        lifecycle = (
            Lifecycle(
                workspace,
                plan,
                hooks,
                args.audit_log,
                warn=lambda message: print(display(message), file=sys.stderr),
            )
            if args.hooks or args.audit_log
            else None
        )
        if args.dependency_sandbox:
            dependency_sandbox = DependencySandbox()
            dependency_sandbox.register(workspace)
        def report_tool_result(result):
            details = {}
            if "verification" in result.data and result.name == "run_command":
                details["verification"] = result.data["verification"]
            if result.name == "run_command" and isinstance(result.data.get("exitCode"), int):
                details["exitCode"] = result.data["exitCode"]
            if result.name in {"read_file", "create_file", "edit_file", "git_diff"}:
                path = result.data.get("path")
                if isinstance(path, str) and len(path) <= 512:
                    details["path"] = display(path)
                line = result.data.get("startLine", result.data.get("start"))
                if isinstance(line, int) and not isinstance(line, bool) and line > 0:
                    details["line"] = line
            event("tool_result", text=result.name, outcome=result.status, **details)
            if result.name == "update_tasks" and result.status == "completed":
                event("checklist", tasks=workspace.tasks)

        agent = CodingAgent(
            ModelAdapter(settings),
            workspace,
            plan_only=plan,
            on_tool=lambda name: (
                event("tool", text=display(name)) if args.ink
                else print(display(f"[tool] {name}"), file=sys.stderr)
            ),
            skill=skill,
            lifecycle=lifecycle,
            scopes=scopes,
            on_tool_result=report_tool_result if args.ink else None,
            on_progress=(lambda phase, step: event("phase", phase=phase, step=step)) if args.ink else None,
        )
        agent.history = history

        stream = (args.ink or sys.stdout.isatty()) if args.stream is None else args.stream

        def save(messages=None, executing=False):
            nonlocal session_id, revision, saved_subtasks
            pending = {"messages": messages, "executing": executing} if messages else None
            records = subtasks.snapshot() if subtasks is not None else saved_subtasks
            session_id, revision = sessions.save(
                session_id,
                revision,
                agent.history,
                plan,
                workspace.tasks,
                pending=pending,
                subtasks=records,
            )
            saved_subtasks = records

        def finish_subtasks():
            nonlocal revision, saved_subtasks
            if subtasks is None:
                return
            subtasks.close()
            records = subtasks.snapshot()
            if sessions is not None and session_id and records != saved_subtasks:
                revision = sessions.update_subtasks(session_id, revision, records)
                saved_subtasks = records

        def mode_name(value):
            return "plan" if value else "act"

        def change_mode(target, reason):
            nonlocal plan
            previous = mode_name(plan)
            if target != plan:
                if target and subtasks is not None:
                    subtasks.stop_writable()
                if mcp_config is not None:
                    mcp.reconnect(mcp_config, workspace, target)
                plan = target
                agent.set_mode(plan)
                if lifecycle:
                    lifecycle.record("mode_change", "allowed", previousMode=previous, reason=reason)

        def release_dependency_sandbox():
            if dependency_sandbox:
                try:
                    dependency_sandbox.close()
                except (OSError, subprocess.TimeoutExpired) as exc:
                    print(display(f"Dependency sandbox cleanup failed: {exc}"), file=sys.stderr)

        def run_task(task):
            streamed = False

            def output(delta):
                nonlocal streamed
                streamed = True
                if args.ink:
                    event("delta", text=display(delta))
                else:
                    print(display(delta), end="", flush=True)

            previous = len(agent.history)
            try:
                answer = agent.run(
                    task,
                    on_text=output if stream else None,
                    checkpoint=save if sessions is not None else None,
                    check_cancelled=ink_input.check_cancelled if ink_input else None,
                    spec_task=isinstance(task, SpecTask),
                )
                if args.ink:
                    event("answer", text=display(answer))
                elif not streamed:
                    print(display(answer))
            except HarnessError as exc:
                if args.ink:
                    event("turn_error", text=display(str(exc)))
                raise
            finally:
                try:
                    if streamed and not args.ink:
                        print()
                    if sessions is not None and len(agent.history) != previous:
                        save()
                finally:
                    release_dependency_sandbox()
                    if args.ink:
                        event("turn_status", status=getattr(agent, "last_turn_status", "failed"))

        if args.ink:
            ink_input = InkInput(sys.stdin.fileno())
            if resume:
                restored = []
                for turn in history[-40:]:
                    if not turn:
                        continue
                    restored.append({"role": "user", "text": display(turn[0]["content"][:6000])})
                    if len(turn) > 1 and turn[-1]["role"] == "assistant":
                        restored.append({"role": "assistant", "text": display(turn[-1]["content"][:30000])})
                event("history", messages=restored)
        if args.task and not ink_input:
            run_task(args.task)
            return 0

        if not args.ink:
            print(display(f"Mercury · {mode_name(plan)} · {workspace.root}"))
            print("/help lists commands.")
        initial_task = args.task
        while True:
            try:
                if initial_task is not None:
                    task = initial_task.strip()
                    initial_task = None
                    event("initial_task", text=display(task))
                    if task:
                        run_task(task)
                    continue
                elif ink_input:
                    ink_input.cancelled.clear()
                    event("ready", mode=mode_name(plan), provider=settings.llm_provider,
                          session=session_id, checklist=workspace.tasks)
                    incoming = ink_input.read()
                    task = incoming.strip()
                    if isinstance(incoming, SpecTask):
                        if task:
                            run_task(SpecTask(task))
                        continue
                    if isinstance(incoming, DraftTask):
                        agent.set_mode(True)
                        try:
                            if task:
                                run_task(task)
                        finally:
                            agent.set_mode(plan)
                        continue
                else:
                    task = input("mercury> ").strip()
                command, _, value = task.partition(" ")
                value = value.strip()
                if task == "/quit":
                    return 0
                if task == "/help":
                    print(f"Mode: {mode_name(plan)}")
                    print("/mode [plan|act]  /sessions  /resume <ID|latest>")
                    print("/reset  /id  /tasks  /subtasks  /quit")
                    print("/skills  /skill [name|--clear]  /status  /mcp [reconnect]")
                elif task == "/skills":
                    for name, item in sorted(discover_skills(workspace).items()):
                        selected = (
                            " (active)" if agent.skill and agent.skill.entry == item.entry else ""
                        )
                        print(
                            display(
                                f"{name}{selected}\t{item.entry.relative_to(workspace.root).as_posix()}"
                            )
                        )
                elif command == "/skill":
                    if value:
                        try:
                            selected = (
                                None if value == "--clear" else select_named_skill(workspace, value)
                            )
                        except (OSError, ValueError) as exc:
                            print(display(str(exc)), file=sys.stderr)
                            continue
                        agent.set_skill(selected)
                        if lifecycle:
                            lifecycle.record(
                                "skill_change", "completed", active=selected is not None
                            )
                    print(display(f"Skill: {agent.skill.name if agent.skill else 'none'}"))
                elif task == "/status":
                    available = agent.catalog
                    external = sum(name.startswith("mcp__") for name in available)
                    print(
                        display(
                            f"Mode: {mode_name(plan)}\n"
                            f"Session: {session_id or 'unsaved'}\n"
                            f"Skill: {agent.skill.name if agent.skill else 'none'}\n"
                            f"Model: {settings.llm_provider}/{settings.llm_model}\n"
                            f"Input budget: {agent.model.budget.limit} ({agent.model.budget.method})\n"
                            f"Mode-available tools: {len(available)} ({external} MCP)"
                        )
                    )
                elif command == "/mcp":
                    if value not in ("", "reconnect"):
                        print("Usage: /mcp [reconnect]")
                    elif mcp_config is None:
                        print("No MCP configuration. Start with --mcp-config.")
                    else:
                        if value == "reconnect":
                            mcp.reconnect(mcp_config, workspace, plan)
                            agent.set_mode(plan)
                            if lifecycle:
                                lifecycle.record("mcp_reconnect", "completed")
                        for service, state, count in mcp.status():
                            print(f"{service}: {state} ({count} tools)")
                elif task == "/subtasks":
                    records = subtasks.snapshot() if subtasks is not None else saved_subtasks
                    for record in records:
                        location = record.get("worktree") or ""
                        print(
                            display(f"{record['taskId']}  {record['result']['status']}  {location}")
                        )
                    if not records:
                        print("No subtasks in this session.")
                elif command == "/mode":
                    if not value or value == mode_name(plan):
                        print(f"Mode: {mode_name(plan)}")
                    elif value not in ("plan", "act"):
                        print("Usage: /mode [plan|act]")
                    elif (value == "plan") != plan:
                        if value == "act" and not approve_operation("Switch this session to coding mode?"):
                            if lifecycle:
                                lifecycle.record(
                                    "mode_change",
                                    "denied",
                                    targetMode="act",
                                    reason="approval_denied",
                                )
                            print("Mode remains plan.")
                        else:
                            change_mode(
                                value == "plan",
                                "user_confirmed" if value == "act" else "user_requested",
                            )
                            if sessions is not None:
                                save()
                            print(f"Mode: {mode_name(plan)}")
                elif command in ("/sessions", "/resume"):
                    if sessions is None:
                        print("Session storage is disabled.")
                    elif command == "/sessions":
                        for saved_id, updated in sessions.list():
                            print(f"{saved_id}  {updated} UTC")
                    elif not value:
                        print("Usage: /resume <ID|latest>")
                    else:
                        try:
                            saved = sessions.load(value, include_subtasks=True)
                        except ValueError as exc:
                            print(display(str(exc)), file=sys.stderr)
                            continue
                        if (
                            plan
                            and not saved[3]
                            and not approve_operation("Resume this session in coding mode?")
                        ):
                            if lifecycle:
                                lifecycle.record(
                                    "mode_change",
                                    "denied",
                                    targetMode="act",
                                    reason="approval_denied",
                                )
                            continue
                        if subtasks is not None:
                            finish_subtasks()
                            subtasks.reset()
                            if session_id == saved[0]:
                                saved = sessions.load(value, include_subtasks=True)
                            subtasks.restore(saved[5])
                        (
                            session_id,
                            revision,
                            agent.history,
                            saved_mode,
                            workspace.tasks,
                            saved_subtasks,
                        ) = saved
                        change_mode(saved_mode, "session_restored")
                        agent.set_skill(skill)
                        agent.session_started = False
                        print(f"Session: {session_id} ({mode_name(plan)})")
                elif task == "/reset":
                    if subtasks is not None:
                        finish_subtasks()
                        subtasks.reset()
                    agent.history.clear()
                    workspace.tasks.clear()
                    agent.session_started = False
                    agent.set_skill(skill)
                    session_id, revision = None, 0
                    saved_subtasks = []
                elif task == "/id":
                    print(session_id or "No saved session yet.")
                elif task == "/tasks":
                    for item in workspace.tasks:
                        print(display(f"[{item['status']}] {item['title']}"))
                elif task.startswith("/"):
                    print("Unknown command. Use /help.")
                elif task:
                    try:
                        run_task(task)
                    except KeyboardInterrupt:
                        if ink_input:
                            raise
                        print("\nTurn cancelled.", file=sys.stderr)
            except KeyboardInterrupt:
                if not ink_input:
                    raise
                event("cancelled")
            except HarnessError as exc:
                print(display(str(exc)), file=sys.stderr)
            except EOFError:
                return 0
    except subprocess.CalledProcessError:
        print("Mercury requires a local Git working directory.", file=sys.stderr)
        return 1
    except (HarnessError, OSError, ValueError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print(display(str(exc)), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        if ink_input:
            event("cancelled")
        return 130
    finally:
        if finish_subtasks is not None:
            try:
                finish_subtasks()
            except (OSError, ValueError, sqlite3.Error) as exc:
                print(display(str(exc)), file=sys.stderr)
        mcp.close()


if __name__ == "__main__":
    raise SystemExit(main())
