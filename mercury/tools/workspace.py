"""Local repository tools for the coding agent."""

from dataclasses import dataclass
import difflib
from fnmatch import fnmatchcase
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from itertools import islice
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import webbrowser
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

from mercury.tools.diff import diff_page
from mercury.tools.node_launchers import NODE_RUNNERS
from mercury.tools.contracts import PreparedAction, ToolCall, ToolExecutionError, ToolSpec
from mercury.tools.registry import ToolRegistry

TEXT_LIMIT = 128 * 1024
RESULT_LIMIT = 5000


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ListFiles(Arguments):
    pattern: str = Field(default="*", max_length=200)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=200, ge=1, le=200)


class SearchCursor(Arguments):
    path: str
    line: int = Field(ge=0)


class Search(Arguments):
    query: str = Field(min_length=1, max_length=300)
    pattern: str = Field(default="*", max_length=200)
    limit: int = Field(default=30, ge=1, le=100)
    cursor: SearchCursor | None = None


class ReadFile(Arguments):
    path: str
    start: int = Field(default=1, ge=1)
    count: int = Field(default=80, ge=1, le=200)


class EditFile(Arguments):
    path: str
    old: str = Field(min_length=1, max_length=15000)
    new: str = Field(max_length=15000)
    snapshot: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class EditFiles(Arguments):
    changes: list[EditFile] = Field(min_length=1, max_length=8)


class CreateFile(Arguments):
    path: str
    content: str = Field(max_length=15000)


class RunCommand(Arguments):
    argv: list[str] = Field(min_length=1, max_length=50)
    timeout: int = Field(default=60, ge=1, le=300)


class HtmlPreview(Arguments):
    path: str = Field(min_length=1, max_length=1024)


class LocalService(Arguments):
    port: int = Field(ge=1, le=65535)
    path: str = Field(default="/", pattern=r"^/(?:[^/\s][^\s]*)?$", max_length=256)


class CommandPolicy(Arguments):
    allow_worktree_writes: list[str] = Field(default_factory=list, max_length=100)
    allow: list[list[str]] = Field(default_factory=list, max_length=100)
    deny: list[list[str]] = Field(default_factory=list, max_length=100)


class GitDiff(Arguments):
    path: str | None = None
    staged: bool = False
    offset: int = Field(default=0, ge=0, le=2**63 - 1)
    count: int = Field(default=512, ge=128, le=2048)
    snapshot: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class FileChange:
    path: str
    before: bytes | None
    after: bytes
    start: int
    old_end: int | None
    new_end: int | None

    def location(self):
        return {
            "path": self.path,
            "startLine": self.start,
            "oldEndLine": self.old_end,
            "newEndLine": self.new_end,
        }


class Task(Arguments):
    title: str = Field(min_length=1, max_length=100)
    status: Literal["pending", "in_progress", "done"]


class TaskList(Arguments):
    tasks: list[Task] = Field(max_length=8)


class Workspace:
    def __init__(
        self,
        root: Path,
        approve: Callable[[str], bool],
        command_policy: CommandPolicy | None = None,
        *,
        new_worktree: bool = False,
    ):
        self.root = root.resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("Workspace must be a directory.")
        self.command_policy = command_policy or CommandPolicy()
        self.new_worktree = new_worktree
        self.tasks = []
        self.registry = ToolRegistry(
            {
                "list_files": ToolSpec(ListFiles, self.list_files, plan_allowed=True, concurrency_safe=True),
                "search": ToolSpec(Search, self.search, plan_allowed=True, concurrency_safe=True),
                "read_file": ToolSpec(ReadFile, self.read_file, plan_allowed=True, concurrency_safe=True),
                "git_diff": ToolSpec(GitDiff, self.git_diff, plan_allowed=True, concurrency_safe=True),
                "update_tasks": ToolSpec(TaskList, self.update_tasks, plan_allowed=True),
                "edit_file": ToolSpec(EditFile, self.edit_file, prepare_action=True),
                "edit_files": ToolSpec(EditFiles, self.edit_files, prepare_action=True),
                "create_file": ToolSpec(CreateFile, self.create_file, prepare_action=True),
                "run_command": ToolSpec(RunCommand, self.run_command, prepare_action=True),
                "open_html_preview": ToolSpec(HtmlPreview, self.open_html_preview, prepare_action=True),
                "check_local_service": ToolSpec(LocalService, self.check_local_service, prepare_action=True),
            },
            approve,
        )

    def catalog(self, plan_only=False):
        return self.registry.catalog(plan_only)

    def call(self, name, arguments):
        return self.registry.execute(
            ToolCall(tool=name, arguments=arguments), raise_errors=True
        ).data

    def open_html_preview(self, args):
        """Launch a standalone workspace HTML page in the local browser after approval."""
        path = self.path(args.path)
        if path.suffix.lower() not in {".html", ".htm"} or not path.is_file():
            raise ValueError("Choose an existing HTML file in this workspace.")

        def open_page():
            current = self.path(args.path)
            if current != path or not current.is_file():
                raise ValueError("HTML preview changed during approval.")
            if not webbrowser.open_new_tab(current.as_uri()):
                raise OSError("Could not launch the local browser.")
            return {"status": "opened", "path": args.path}

        return PreparedAction(run=open_page, preview=f"Open local HTML preview\n{path}")

    def check_local_service(self, args):
        """Check an HTTP path on IPv4 loopback. Report ready only on a successful response."""
        url = f"http://127.0.0.1:{args.port}{args.path}"

        def probe():
            connection = HTTPConnection("127.0.0.1", args.port, timeout=3)
            try:
                connection.request("GET", args.path)
                code = connection.getresponse().status
            except HTTPException as exc:
                raise OSError("Local service did not return a valid HTTP response.") from exc
            finally:
                connection.close()
            if not 200 <= code < 300:
                raise ToolExecutionError("Local service did not return a success status.", {"httpStatus": code})
            return {"status": "ready", "url": url, "httpStatus": code}

        return PreparedAction(run=probe, preview=f"Check local service\n{url}")

    def activate_skill(self, skill):
        self.registry.specs.pop("read_skill_resource", None)
        if skill is None or not skill.entry.is_relative_to(self.root):
            return

        def read_resource(args):
            """Read a text page from references/ of the selected skill."""
            return self.read_text_page(skill.resource(args.path), args, limit=1600)

        self.registry.specs["read_skill_resource"] = ToolSpec(
            ReadFile, read_resource, plan_allowed=True
        )

    def instructions(self, targets=()):
        directories = {self.root}
        for relative in targets:
            path = self.path(relative)
            directory = path if path.is_dir() else path.parent
            while directory != self.root:
                directories.add(directory)
                directory = directory.parent
        for directory in sorted(directories, key=lambda p: (len(p.parts), str(p))):
            yield from self.directory_instructions(directory)

    def directory_instructions(self, directory):
        for name in ("CLAUDE.md", "AGENTS.md"):
            try:
                relative = (directory / name).relative_to(self.root).as_posix()
                path = self.path(relative)
                if path.is_file():
                    yield relative, self.load(path).decode("utf-8-sig")
            except (OSError, ValueError):
                continue

    def update_tasks(self, args):
        """Replace the session checklist with up to eight tasks. Include carried-over tasks."""
        self.tasks = [task.model_dump() for task in args.tasks]
        return {"status": "updated", "count": len(self.tasks)}

    def path(self, relative):
        return self.confined_path(self.root, relative)

    @staticmethod
    def confined_path(root, relative):
        path = Path(relative)
        if path.anchor or not path.parts or ".." in path.parts or ":" in str(path):
            raise ValueError("Use a workspace-relative file path.")
        if any(part.rstrip(" .").lower() == ".git" for part in path.parts):
            raise ValueError("Git metadata is outside the file tool scope.")
        target = root / path
        for parent in (target, *target.parents):
            if parent == root:
                break
            try:
                info = parent.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or (
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise ValueError("File tools do not follow symbolic links or junctions.")
        if not target.resolve().is_relative_to(root):
            raise ValueError("Path resolves outside the workspace.")
        return target

    def tracked_paths(self):
        output = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=self.root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=15,
        ).stdout
        return sorted(set(os.fsdecode(output).split("\0")) - {""})

    def git_diff(self, args):
        """Read a tracked Git diff page and hunk locations. Continue with nextOffset and snapshot."""
        command = [
            "git",
            "-c",
            "core.quotePath=false",
            "--literal-pathspecs",
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "--no-renames",
            "--relative",
            "--src-prefix=a/",
            "--dst-prefix=b/",
        ]
        if args.staged:
            command.append("--cached")
        command.append("--")
        if args.path:
            self.path(args.path)
            command.append(args.path)
        else:
            command.append(".")
        with tempfile.TemporaryFile() as output:
            subprocess.run(
                command,
                cwd=self.root,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=15,
            )
            return diff_page(output, args.offset, args.count, args.snapshot)

    def matching_paths(self, pattern, start_path=""):
        for name in self.tracked_paths():
            if name < start_path or not fnmatchcase(name, pattern):
                continue
            try:
                path = self.path(name)
                if path.is_file():
                    yield name, path
            except (OSError, ValueError):
                continue

    def list_files(self, args):
        """List tracked and non-ignored untracked files matching a glob. Continue with nextOffset."""
        names = [
            name
            for name, _ in islice(
                self.matching_paths(args.pattern), args.offset, args.offset + args.limit + 1
            )
        ]
        has_more = len(names) > args.limit
        result = {"paths": names[: args.limit], "hasMore": has_more}
        if has_more:
            result["nextOffset"] = args.offset + args.limit
        if not names and args.offset == 0 and "," in args.pattern:
            result["hint"] = (
                "No matches for this single glob. Commas are literal, not separators. "
                "Read known paths directly or make separate calls with one glob each."
            )
        return result

    @staticmethod
    def load(path):
        if not path.is_file():
            raise ValueError("Expected a regular file.")
        with path.open("rb") as stream:
            data = stream.read(TEXT_LIMIT + 1)
        if len(data) > TEXT_LIMIT or b"\0" in data:
            raise ValueError("Expected a UTF-8 text file up to 128 KiB.")
        return data

    def read_file(self, args):
        """Read UTF-8 lines and a snapshot that can be passed to edit_file."""
        return self.read_text_page(self.path(args.path), args)

    def read_text_page(self, path, args, limit=3200):
        content = self.load(path)
        lines = content.decode("utf-8-sig").splitlines()
        selected = []
        size = 0
        next_line = None
        line_truncated = False
        end = min(len(lines), args.start - 1 + args.count)
        for index in range(args.start - 1, end):
            line = lines[index]
            preview = line[:250]
            size += len(json.dumps(preview, ensure_ascii=False).encode("utf-8")) + 2
            if size > limit:
                end = index
                break
            selected.append(preview)
            line_truncated |= preview != line
        if end < len(lines):
            next_line = end + 1
        return {
            "path": args.path,
            "start": args.start,
            "totalLines": len(lines),
            "lines": selected,
            "nextStart": next_line,
            "lineTruncated": line_truncated,
            "snapshot": sha256(content).hexdigest(),
        }

    def search(self, args):
        """Find case-insensitive literal matches. Pass nextCursor as cursor for the next page."""
        hits = []
        size = 0
        query = args.query.casefold()
        start_path = args.cursor.path if args.cursor else ""
        for index, (name, path) in enumerate(self.matching_paths(args.pattern, start_path)):
            if index == 3000:
                return {"matches": hits, "truncated": True, "nextCursor": {"path": name, "line": 0}}
            try:
                lines = self.load(path).decode("utf-8-sig").splitlines()
            except (OSError, ValueError):
                continue
            skip = args.cursor.line if args.cursor and name == start_path else 0
            for number, line in enumerate(lines[skip:], skip + 1):
                folded = line.casefold()
                match = folded.find(query)
                if match < 0:
                    continue
                column = match
                if len(folded) != len(line):
                    remaining = match
                    for column, char in enumerate(line):
                        remaining -= len(char.casefold())
                        if remaining < 0:
                            break
                start = max(0, column - 40)
                hit = {
                    "path": name,
                    "line": number,
                    "column": column + 1,
                    "text": line[start : start + 160],
                    "textStartColumn": start + 1,
                }
                size += len(json.dumps(hit, ensure_ascii=True))
                if hits and (len(hits) == args.limit or size > 3200):
                    last = hits[-1]
                    return {
                        "matches": hits,
                        "truncated": True,
                        "nextCursor": {"path": last["path"], "line": last["line"]},
                    }
                hits.append(hit)
        return {"matches": hits, "truncated": False, "nextCursor": None}

    def edit_file(self, args):
        """Replace one occurrence after diff approval. Pass the snapshot from read_file when known."""
        return self.write(self.replacement(args))

    def replacement(self, args):
        before = self.load(self.path(args.path))
        if args.snapshot is not None and args.snapshot != sha256(before).hexdigest():
            raise ValueError(f"{args.path}: read snapshot is stale. Read the file again.")
        source = before.decode("utf-8")
        old, new = args.old, args.new
        if "\r\n" in source and "\n" not in source.replace("\r\n", ""):
            old = old.replace("\r\n", "\n").replace("\n", "\r\n")
            new = new.replace("\r\n", "\n").replace("\n", "\r\n")
        index = source.find(old)
        if index < 0 or source.find(old, index + 1) >= 0:
            raise ValueError("Old text must match exactly once. Read the file and narrow the edit.")
        after = (source[:index] + new + source[index + len(old) :]).encode("utf-8")
        self.validate_text(after)
        start = source.count("\n", 0, index) + 1
        return FileChange(
            args.path, before, after, start, self.end_line(old, start), self.end_line(new, start)
        )

    @staticmethod
    def end_line(text, start):
        return start + text.count("\n") - int(text.endswith("\n")) if text else None

    def edit_files(self, args):
        """Preview and approve up to eight replacements across distinct existing files together."""
        seen = set()
        edits = []
        for change in args.changes:
            path = self.path(change.path)
            if path in seen:
                raise ValueError("List each file only once in an edit batch.")
            seen.add(path)
            edit = self.replacement(change)
            if edit.before != edit.after:
                edits.append(edit)
        if not edits:
            return {"status": "unchanged", "paths": []}
        previews = "\n\n".join(self.preview(edit) for edit in edits)
        locations = [edit.location() for edit in edits]
        return PreparedAction(
            run=lambda: self.apply_edits(edits),
            permission=self.write_permission(edit.path for edit in edits),
            preview=f"Edit {len(edits)} files\n{previews}",
            denied_data={"status": "denied", "paths": [], "locations": locations},
        )

    def apply_edits(self, edits):
        for edit in edits:
            try:
                self.check_snapshot(self.path(edit.path), edit.before)
            except (OSError, ValueError) as exc:
                raise ToolExecutionError(
                    str(exc),
                    {
                        "status": "not_applied",
                        "failedPath": edit.path,
                        "restoredPaths": [],
                        "reviewPaths": [edit.path],
                        "notWrittenPaths": [item.path for item in edits],
                        "locations": [item.location() for item in edits],
                    },
                ) from exc
        applied = []
        try:
            for edit in edits:
                self.publish(edit.path, edit.before, edit.after)
                applied.append(edit)
        except (OSError, ValueError, KeyboardInterrupt) as exc:
            restored = []
            review = []
            for written in reversed(applied):
                try:
                    self.publish(written.path, written.after, written.before)
                    restored.append(written.path)
                except (OSError, ValueError):
                    review.append(written.path)
            not_written = [item.path for item in edits[len(applied) + 1 :]]
            try:
                self.check_snapshot(self.path(edit.path), edit.before)
                not_written.insert(0, edit.path)
            except (OSError, ValueError):
                review.append(edit.path)
            report = {
                "status": "partial" if review else "rolled_back" if restored else "not_applied",
                "failedPath": edit.path,
                "paths": [],
                "restoredPaths": restored,
                "reviewPaths": review,
                "notWrittenPaths": not_written,
                "locations": [item.location() for item in edits],
            }
            if isinstance(exc, KeyboardInterrupt):
                exc.tool_data = report
                raise
            raise ToolExecutionError(str(exc), report) from exc
        return {
            "status": "written",
            "paths": [edit.path for edit in edits],
            "locations": [edit.location() for edit in edits],
        }

    def create_file(self, args):
        """Create a new UTF-8 file after diff approval. Its parent directory must exist."""
        return self.write(
            FileChange(
                args.path,
                None,
                args.content.encode("utf-8"),
                1,
                None,
                self.end_line(args.content, 1),
            )
        )

    @staticmethod
    def validate_text(data):
        if len(data) > TEXT_LIMIT or b"\0" in data:
            raise ValueError("The result must be UTF-8 text up to 128 KiB.")

    def write(self, edit):
        relative, before, after = edit.path, edit.before, edit.after
        path = self.path(relative)
        self.validate_text(after)
        if before == after:
            return {"status": "unchanged", **edit.location()}
        if before is None and (path.exists() or not path.parent.is_dir()):
            raise ValueError("Choose a new file in an existing directory.")

        def apply():
            self.publish(relative, before, after)
            return {"status": "written", **edit.location()}

        return PreparedAction(
            run=apply,
            permission=self.write_permission([relative]),
            preview=self.preview(edit),
            denied_data={"status": "denied", **edit.location()},
        )

    def write_permission(self, paths):
        allowed = self.command_policy.allow_worktree_writes
        return (
            "allow"
            if self.new_worktree and allowed and all(path in allowed for path in paths)
            else "confirm"
        )

    @staticmethod
    def preview(edit):
        def diff_lines(value):
            return [line + "\n" for line in value.splitlines()]

        original = (edit.before or b"").decode("utf-8")
        revised = edit.after.decode("utf-8")
        diff = "".join(
            difflib.unified_diff(
                diff_lines(original),
                diff_lines(revised),
                fromfile=edit.path if edit.before is not None else "/dev/null",
                tofile=edit.path,
            )
        )
        preview = diff or "Only line endings or file existence change."
        if original.endswith("\n") != revised.endswith("\n"):
            preview += f"\nFinal newline after edit: {revised.endswith(chr(10))}"
        return f"Write {edit.path}:{edit.start}\n{preview}"

    def check_snapshot(self, path, before):
        if self.load(path) != before:
            raise ValueError(
                f"{path.relative_to(self.root)}: file changed while awaiting approval. Read it again."
            )

    def publish(self, relative, before, after):
        path = self.path(relative)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(after)
                stream.close()
                if before is None:
                    # Publish the complete file only if the destination is still absent.
                    os.link(temporary, path)
                else:
                    temporary.chmod(stat.S_IMODE(path.stat().st_mode))
                    self.check_snapshot(path, before)
                    temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)

    def run_command(self, args):
        """Run exact arguments under the user's command policy, with approval by default."""
        if not args.argv[0] or any("\0" in arg for arg in args.argv):
            raise ValueError("Expected a non-empty executable and valid arguments.")
        requested = args.argv
        resolved = self.resolve_command(requested)
        permission = self.command_permission(requested)
        if resolved != requested:
            if self.command_permission(resolved) == "deny":
                permission = "deny"
            args = args.model_copy(update={"argv": resolved})
        command = json.dumps(resolved, ensure_ascii=False)
        return PreparedAction(
            run=lambda: self.execute_command(args),
            permission=permission,
            preview=f"Run in {self.root} (timeout {args.timeout}s)\n{command}",
            denied_data=(
                {"status": "denied", "message": "Blocked by the workspace command policy."}
                if permission == "deny"
                else {"status": "denied"}
            ),
        )

    def resolve_command(self, argv):
        name = argv[0].lower()
        if os.name == "nt":
            relative = argv[0].replace("\\", "/").removeprefix("./")
            prefix = "node_modules/.bin/"
            if relative.startswith(prefix):
                runner = relative[len(prefix):].removesuffix(".cmd")
                entry = NODE_RUNNERS.get(runner)
                node = shutil.which("node.exe")
                if entry and node:
                    path = self.path(entry)
                    if path.is_file():
                        return [node, str(path), *argv[1:]]
        if os.name == "nt" and name in {"npm", "npx"}:
            launcher = shutil.which(name + ".cmd")
            if launcher:
                node = Path(launcher).with_name("node.exe")
                cli = node.parent / "node_modules" / "npm" / "bin" / (name + "-cli.js")
                if node.is_file() and cli.is_file():
                    return [str(node), str(cli), *argv[1:]]
        return argv

    def command_permission(self, argv):
        if argv in self.command_policy.deny:
            return "deny"
        return "allow" if argv in self.command_policy.allow else "confirm"

    def execute_command(self, args):
        with tempfile.TemporaryFile() as output:
            try:
                result = subprocess.run(
                    args.argv,
                    cwd=self.root,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    env={
                        key: value for key, value in os.environ.items()
                        if key.upper() not in {"DEEPSEEK_API_KEY", "MERCURY_LLM_API_KEY"}
                    },
                    timeout=args.timeout,
                    check=False,
                )
                status = {"status": "finished", "exitCode": result.returncode}
            except subprocess.TimeoutExpired:
                status = {"status": "timed_out"}
            size = output.tell()
            output.seek(max(0, size - RESULT_LIMIT))
            return {
                **status,
                "output": output.read(RESULT_LIMIT).decode("utf-8", "replace"),
                "truncated": size > RESULT_LIMIT,
            }
