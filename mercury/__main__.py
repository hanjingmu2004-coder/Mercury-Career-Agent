"""Mercury's terminal entry point."""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unicodedata

from mercury.execution.config import Settings
from mercury.execution.runtime import HarnessError
from mercury.governance.hooks import HookConfig, Lifecycle
from mercury.lifecycle.coding import CodingAgent
from mercury.lifecycle.session import Sessions
from mercury.lifecycle.subtasks import Subtasks
from mercury.skills.registry import discover_skills, select_skill
from mercury.tooling.mcp import MCPServices, load_config as load_mcp_config
from mercury.tooling.model import ModelAdapter
from mercury.tooling.workspace import CommandPolicy, Workspace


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
    if args.worktree and (args.sessions or args.resume or args.export_session or args.list_skills):
        parser.error("Use --workspace to list or resume sessions in an existing worktree.")
    mcp = MCPServices(warn=lambda message: print(display(message), file=sys.stderr))
    subtasks = None
    try:
        policy = None
        if args.command_policy:
            policy = CommandPolicy.model_validate_json(Workspace.load(args.command_policy))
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
                raise ValueError("Configure MERCURY_LLM_PROVIDER for Ollama or a compatible model.")
        workspace = Workspace(args.workspace, approve, command_policy=policy)
        subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=workspace.root,
            check=True,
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
                capture_output=True,
                timeout=60,
            )
            if result.returncode:
                raise ValueError(result.stderr.decode("utf-8", "replace").strip())
            workspace = Workspace(target, approve, command_policy=policy)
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
        session_id, revision, history, saved_plan = None, 0, [], False
        if args.resume:
            session_id, revision, history, saved_plan, workspace.tasks = sessions.load(args.resume)
        plan = saved_plan if args.plan is None else args.plan
        if mcp_config is not None:
            mcp.connect(mcp_config, workspace, plan)
        if args.subtasks or args.write_subtasks:
            subtasks = Subtasks(workspace, settings)
            subtasks.register(writable=args.write_subtasks and not plan)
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
        agent = CodingAgent(
            ModelAdapter(settings),
            workspace,
            plan_only=plan,
            on_tool=lambda name: print(display(f"[tool] {name}"), file=sys.stderr),
            skill=skill,
            lifecycle=lifecycle,
            scopes=scopes,
        )
        agent.history = history

        stream = sys.stdout.isatty() if args.stream is None else args.stream

        def run_task(task):
            nonlocal session_id, revision
            streamed = False

            def output(delta):
                nonlocal streamed
                streamed = True
                print(display(delta), end="", flush=True)

            def save(messages=None, executing=False):
                nonlocal session_id, revision
                pending = {"messages": messages, "executing": executing} if messages else None
                session_id, revision = sessions.save(
                    session_id, revision, agent.history, plan, workspace.tasks, pending=pending
                )

            previous = len(agent.history)
            try:
                answer = agent.run(
                    task,
                    on_text=output if stream else None,
                    checkpoint=save if sessions is not None else None,
                )
                if not streamed:
                    print(display(answer))
            finally:
                if streamed:
                    print()
                if sessions is not None and len(agent.history) != previous:
                    save()

        if args.task:
            run_task(args.task)
            return 0

        mode = "plan" if plan else "coding"
        print(display(f"Mercury · {mode} · {workspace.root}"))
        print("/reset starts a new session. /id shows the ID. /tasks shows progress. /quit exits.")
        while True:
            try:
                task = input("mercury> ").strip()
                if task == "/quit":
                    return 0
                if task == "/reset":
                    agent.history.clear()
                    workspace.tasks.clear()
                    agent.session_started = False
                    session_id, revision = None, 0
                elif task == "/id":
                    print(session_id or "No saved session yet.")
                elif task == "/tasks":
                    for item in workspace.tasks:
                        print(display(f"[{item['status']}] {item['title']}"))
                elif task:
                    try:
                        run_task(task)
                    except KeyboardInterrupt:
                        print("\nTurn cancelled.", file=sys.stderr)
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
        return 130
    finally:
        if subtasks is not None:
            subtasks.close()
        mcp.close()


if __name__ == "__main__":
    raise SystemExit(main())
