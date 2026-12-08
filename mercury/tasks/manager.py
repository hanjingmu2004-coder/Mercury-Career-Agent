"""Isolated, cancellable repository tasks owned by the current CLI invocation."""

from contextlib import suppress
from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
import json
from multiprocessing import get_context
from pathlib import Path
import re
import subprocess
import tempfile
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from mercury.query.engine import CodingAgent
from mercury.tools.diff import diff_page
from mercury.services.models.adapter import ModelAdapter
from mercury.tools.contracts import PreparedAction, ToolSpec
from mercury.tools.workspace import RunCommand, Workspace


READ_TOOLS = {"list_files", "search", "read_file", "git_diff"}
WRITE_TOOLS = {"edit_file", "edit_files", "create_file"}
PATCH_LIMIT = 128 * 1024


class Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class StartTask(Input):
    task: str = Field(min_length=1, max_length=2000)
    steps: int = Field(default=6, ge=1, le=12)


class TaskId(Input):
    taskId: str = Field(pattern=r"^[a-f0-9]{32}$")


class TaskOutput(TaskId):
    wait: float = Field(default=0, ge=0, le=20)


class ReviewTask(TaskId):
    offset: int = Field(default=0, ge=0, le=PATCH_LIMIT)
    snapshot: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class ApplyTask(TaskId):
    snapshot: str = Field(pattern=r"^[0-9a-f]{64}$")


class TestTask(TaskId, RunCommand):
    pass


@dataclass
class Task:
    process: object
    reader: object
    result: dict | None = None
    worktree: Path | None = None
    base: str | None = None
    patch: bytes | None = None
    tests: list[dict] = field(default_factory=list)
    applied: bool = False
    restored: bool = False


def evidence(history):
    locations = {}
    for turn in history:
        for message in turn[2::2]:
            try:
                receipt = json.loads(message["content"])
            except ValueError:
                continue
            if not isinstance(receipt, dict) or receipt.get("outcome") != "completed":
                continue
            data = receipt["data"]
            entries = data.get("matches", []) + data.get("locations", [])
            if receipt["toolResult"] == "read_file" and data["lines"]:
                entries = [{"path": data["path"], "line": data["start"]}]
            for item in entries:
                path = item.get("path")
                line = item.get(
                    "line", item.get("startLine", item.get("newStart") or item.get("oldStart"))
                )
                if isinstance(path, str) and len(path) <= 300 and type(line) is int and line > 0:
                    locations[path, line] = {"path": path, "line": line}
    return list(locations.values())[:20]


def run_agent(settings, root, task, steps, writable=False):
    workspace = Workspace(Path(root), lambda _: writable)
    allowed = READ_TOOLS | WRITE_TOOLS if writable else READ_TOOLS
    workspace.registry.specs = {
        name: spec for name, spec in workspace.registry.specs.items() if name in allowed
    }
    agent = CodingAgent(ModelAdapter(settings), workspace, plan_only=not writable, max_steps=steps)
    answer = agent.run(task + "\nReturn a concise conclusion with file paths and line numbers.")
    return {
        "status": agent.last_turn_status,
        "summary": answer[:2000],
        "locations": evidence(agent.history),
    }


def run_readonly(settings, root, task, steps):
    return run_agent(settings, root, task, steps)


def git(cwd, *args, input=None):
    result = subprocess.run(
        ["git", "-c", "core.fsmonitor=false", *args],
        cwd=cwd,
        input=input,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=20,
    )
    if result.returncode:
        raise ValueError(f"Git {args[0]} failed. Inspect the worktree or conflicting files.")
    return result.stdout


def patch_for(worktree, base):
    git(worktree, "add", "-A")
    stats = git(worktree, "diff", "--cached", "--numstat", "-z", "--no-renames", base)
    if any(row.startswith(b"-\t-\t") for row in stats.split(b"\0")):
        raise ValueError("Only text changes can be accepted from a subtask.")
    raw = git(worktree, "diff", "--cached", "--raw", "-z", "--no-renames", base)
    for row in raw.split(b"\0")[::2]:
        if row and any(
            mode not in (b"000000", b"100644", b"100755") for mode in row[1:].split()[:2]
        ):
            raise ValueError("Only regular file changes can be accepted from a subtask.")
    patch = git(
        worktree,
        "diff",
        "--cached",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--no-renames",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        base,
    )
    if len(patch) > PATCH_LIMIT:
        raise ValueError("Subtask diff exceeds 128 KiB. Review it directly in the worktree.")
    patch.decode("utf-8")
    return patch


def worker(writer, runner, arguments):
    try:
        result = runner(*arguments)
    except (Exception, KeyboardInterrupt):
        result = {"status": "failed", "message": "Subtask did not finish successfully."}
    with writer:
        with suppress(OSError):
            writer.send(result)


class Subtasks:
    def __init__(self, workspace, settings):
        self.workspace = workspace
        self.settings = settings
        self.tasks = {}
        self.context = get_context("spawn")

    def register(self, writable=False):
        self.workspace.registry.specs.update(
            {
                "start_subtask": ToolSpec(StartTask, self.start_readonly, plan_allowed=True),
                "subtask_output": ToolSpec(TaskOutput, self.output, plan_allowed=True),
                "stop_subtask": ToolSpec(TaskId, self.stop, plan_allowed=True),
            }
        )
        if writable:
            self.workspace.registry.specs.update(
                {
                    "start_write_subtask": ToolSpec(
                        StartTask, self.prepare_write, prepare_action=True
                    ),
                    "review_subtask": ToolSpec(ReviewTask, self.review),
                    "test_subtask": ToolSpec(TestTask, self.prepare_test, prepare_action=True),
                    "apply_subtask": ToolSpec(ApplyTask, self.prepare_apply, prepare_action=True),
                }
            )

    def start_readonly(self, args):
        """Start an isolated read-only investigation. Get the conclusion with subtask_output."""
        return self.launch(
            run_readonly, (self.settings, self.workspace.root, args.task, args.steps)
        )

    def prepare_write(self, args):
        """Request approval for an isolated writable task based on the current Git HEAD."""
        if sum(not task.restored for task in self.tasks.values()) >= 12:
            raise ValueError("Subtask limit reached for this invocation.")
        root = Path(git(self.workspace.root, "rev-parse", "--show-toplevel").decode().strip())
        if root.resolve() != self.workspace.root:
            raise ValueError("Writable subtasks require the Git worktree root as the workspace.")
        head = git(self.workspace.root, "rev-parse", "--verify", "HEAD").decode().strip()

        def start():
            target = Path(tempfile.mkdtemp(prefix="mercury-subtask-")) / "worktree"
            git(
                self.workspace.root,
                "worktree",
                "add",
                "--quiet",
                "--detach",
                "--",
                str(target),
                head,
            )
            return self.launch(
                run_agent, (self.settings, target, args.task, args.steps, True), target, head
            )

        return PreparedAction(
            start,
            preview=f"Allow this subtask to edit text in a new worktree at {head[:12]}?\n{args.task}",
        )

    def launch(self, runner, arguments, worktree=None, base=None):
        if sum(not task.restored for task in self.tasks.values()) >= 12:
            raise ValueError("Subtask limit reached for this invocation.")
        task_id = uuid4().hex
        reader, writer = self.context.Pipe(duplex=False)
        process = self.context.Process(target=worker, args=(writer, runner, arguments))
        try:
            process.start()
        except BaseException:
            reader.close()
            raise
        finally:
            writer.close()
        self.tasks[task_id] = Task(process, reader, worktree=worktree, base=base)
        result = {"taskId": task_id, "status": "running"}
        if worktree is not None:
            result["worktree"] = str(worktree)
        return result

    def get(self, task_id):
        task = self.tasks.get(task_id)
        if task is None:
            raise ValueError("Unknown subtask ID.")
        return task

    def snapshot(self):
        records = []
        for task_id, task in self.tasks.items():
            result = self.output(TaskOutput(taskId=task_id))
            records.append(
                {
                    "taskId": task_id,
                    "result": {
                        key: value
                        for key, value in result.items()
                        if key not in ("taskId", "worktree", "applied")
                    },
                    "worktree": str(task.worktree) if task.worktree else None,
                    "base": task.base,
                    "tests": task.tests,
                    "applied": task.applied,
                }
            )
        return records

    def restore(self, records):
        for record in records:
            result = record["result"]
            if result["status"] == "running":
                result = {"status": "interrupted"}
            self.tasks[record["taskId"]] = Task(
                None,
                None,
                result=result,
                worktree=Path(record["worktree"]) if record.get("worktree") else None,
                base=record.get("base"),
                tests=record.get("tests", []),
                applied=record.get("applied", False),
                restored=True,
            )

    def output(self, args):
        """Read the subtask status or conclusion, optionally waiting up to 20 seconds."""
        task = self.get(args.taskId)
        if task.result is None and task.reader.poll(args.wait):
            try:
                task.result = task.reader.recv()
            except (EOFError, OSError):
                task.result = {
                    "status": "failed",
                    "message": "Subtask process exited without a result.",
                }
            task.process.join(timeout=0.2)
        result = {"taskId": args.taskId, **(task.result or {"status": "running"})}
        if task.worktree is not None:
            result["worktree"] = str(task.worktree)
            result["applied"] = task.applied
        return result

    def stop(self, args):
        """Cancel a running subtask and leave the main session available."""
        current = self.output(TaskOutput(taskId=args.taskId))
        if current["status"] != "running":
            return current
        task = self.get(args.taskId)
        self.stop_process(task)
        task.result = {"status": "cancelled"}
        return {"taskId": args.taskId, **task.result}

    def stop_process(self, task):
        if task.process is None:
            return
        if task.process.is_alive():
            task.process.terminate()
            task.process.join(timeout=1)
            if task.process.is_alive():
                task.process.kill()
                task.process.join(timeout=2)
        task.reader.close()

    def writable_task(self, task_id, *, allow_applied=False):
        task = self.get(task_id)
        if task.worktree is None:
            raise ValueError("This subtask does not have a writable worktree.")
        if self.output(TaskOutput(taskId=task_id))["status"] == "running":
            raise ValueError("Wait for the writable subtask to stop first.")
        if task.applied and not allow_applied:
            raise ValueError("This task's patch is already applied.")
        if task.restored:
            if task.result["status"] != "completed":
                raise ValueError("Only completed restored tasks can be reviewed or applied.")
            if not task.base or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", task.base):
                raise ValueError("The saved subtask base commit is invalid.")
            registered = {
                Path(row[9:].decode("utf-8")).resolve()
                for row in git(self.workspace.root, "worktree", "list", "--porcelain", "-z").split(
                    b"\0"
                )
                if row.startswith(b"worktree ")
            }
            if (
                not task.worktree.is_dir()
                or task.worktree.resolve() not in registered
                or task.worktree.resolve() == self.workspace.root
            ):
                raise ValueError("The saved subtask worktree is unavailable in this repository.")
        return task

    def review(self, args):
        """Inspect the isolated worktree diff and test results for its exact snapshot."""
        task = self.writable_task(args.taskId, allow_applied=True)
        patch = patch_for(task.worktree, task.base)
        result = diff_page(BytesIO(patch), args.offset, 1600, args.snapshot)
        task.patch = patch
        return {
            **result,
            "worktree": str(task.worktree),
            "tests": [
                result for result in task.tests if result["snapshot"] == sha256(patch).hexdigest()
            ],
        }

    def prepare_test(self, args):
        """Run an explicitly approved test command in the completed subtask's worktree."""
        task = self.writable_task(args.taskId)
        workspace = Workspace(
            task.worktree, self.workspace.registry.approve, self.workspace.command_policy
        )
        action = workspace.run_command(args)

        def run():
            before = patch_for(task.worktree, task.base)
            result = action.run()
            try:
                after = patch_for(task.worktree, task.base)
            except (OSError, ValueError, subprocess.SubprocessError):
                after = None
            result["snapshot"] = sha256(before).hexdigest() if before == after else None
            task.tests.append(
                {
                    "argv": args.argv,
                    **{key: value for key, value in result.items() if key != "output"},
                }
            )
            task.tests = task.tests[-8:]
            return result

        return PreparedAction(
            run,
            permission=action.permission,
            preview=action.preview,
            denied_data=action.denied_data,
        )

    def prepare_apply(self, args):
        """Request separate approval to apply a previously reviewed patch to the main workspace."""
        task = self.writable_task(args.taskId)
        if task.result["status"] != "completed":
            raise ValueError("Only completed subtasks can be applied.")
        patch = task.patch
        if not patch or sha256(patch).hexdigest() != args.snapshot:
            raise ValueError("Review the patch and supply its matching snapshot first.")

        def apply():
            self.writable_task(args.taskId)
            if patch_for(task.worktree, task.base) != patch:
                raise ValueError("Subtask changes have changed. Review the new patch.")
            git(self.workspace.root, "apply", "--check", "-", input=patch)
            git(self.workspace.root, "apply", "-", input=patch)
            task.applied = True
            return {"status": "written", "snapshot": args.snapshot}

        return PreparedAction(
            apply,
            preview="Apply the reviewed subtask patch to the main workspace?\n"
            + patch.decode("utf-8", "replace"),
        )

    def close(self):
        for task_id, task in self.tasks.items():
            if (
                task.result is None
                and self.output(TaskOutput(taskId=task_id))["status"] == "running"
            ):
                task.result = {"status": "interrupted"}
            self.stop_process(task)

    def stop_writable(self):
        for task_id, task in self.tasks.items():
            if task.worktree is not None:
                self.stop(TaskId(taskId=task_id))

    def reset(self):
        self.close()
        self.tasks.clear()
