"""Repository pagination, snapshot checks, and batch rollback regressions."""

import json
import os
import subprocess
import sys
from unittest.mock import Mock

import pytest

import mercury.cli.main as cli
from mercury.services.models.adapter import ModelAdapter
from mercury.tools.contracts import ToolCall
from mercury.tools.workspace import Workspace


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args])


@pytest.fixture
def repository(tmp_path):
    git(tmp_path, "init", "--quiet")
    return tmp_path


def test_list_files_explains_empty_comma_glob(repository):
    (repository / "README.md").write_text("Mercury", encoding="utf-8")
    workspace = Workspace(repository, lambda _: False)
    empty = workspace.call("list_files", {"pattern": "README.md,package.json,scripts/*"})
    assert empty["paths"] == []
    assert "Commas are literal" in empty["hint"]
    assert workspace.call("read_file", {"path": "README.md"})["lines"] == ["Mercury"]


def test_search_paginates_with_stable_paths_and_line_columns(repository):
    (repository / "a.txt").write_text("prefix\n" + "x" * 200 + "命中\n命中\n", encoding="utf-8")
    (repository / "中文.txt").write_text("命中\n", encoding="utf-8")
    workspace = Workspace(repository, lambda _: False)
    first = workspace.call("search", {"query": "命中", "limit": 1})
    second = workspace.call("search", {"query": "命中", "limit": 1, "cursor": first["nextCursor"]})
    third = workspace.call("search", {"query": "命中", "limit": 1, "cursor": second["nextCursor"]})
    assert first["matches"][0]["line"] == 2
    assert first["matches"][0]["column"] == 201 and "命中" in first["matches"][0]["text"]
    assert second["matches"][0]["line"] == 3
    assert third["matches"][0]["path"] == "中文.txt"
    assert third["nextCursor"] is None
    files = workspace.call("list_files", {"limit": 1})
    assert workspace.call("list_files", {"offset": files["nextOffset"]})["paths"] == ["中文.txt"]


@pytest.mark.parametrize("staged", [False, True])
def test_diff_pages_keep_utf8_and_hunk_locations_and_detect_change(repository, staged):
    name = "中文 文件.txt"
    path = repository / name
    path.write_bytes(b"before\n")
    git(repository, "add", "--", name)
    git(
        repository,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "base",
    )
    path.write_text("新" * 500 + "\n", encoding="utf-8")
    if staged:
        git(repository, "add", "--", name)
    workspace = Workspace(repository, lambda _: False)
    options = {"path": name, "count": 128, "staged": staged}
    first = workspace.call("git_diff", options)
    text, locations = first["diff"], first["locations"]
    offset = first["nextOffset"]
    while offset is not None:
        page = workspace.call(
            "git_diff", {**options, "offset": offset, "snapshot": first["snapshot"]}
        )
        text += page["diff"]
        locations += page["locations"]
        offset = page["nextOffset"]
    assert "+" + "新" * 500 in text and "\ufffd" not in text
    assert {"path": name, "oldStart": 1, "oldCount": 1, "newStart": 1, "newCount": 1} in locations
    path.write_text("changed again\n", encoding="utf-8")
    if staged:
        git(repository, "add", "--", name)
    with pytest.raises(ValueError, match="diff changed"):
        workspace.call(
            "git_diff", {**options, "offset": first["nextOffset"], "snapshot": first["snapshot"]}
        )


def test_read_snapshot_blocks_stale_edits_before_approval(repository):
    name = "模块.py"
    path = repository / name
    path.write_bytes(b"# intro\r\nvalue = 1\r\n")
    approve = Mock(return_value=True)
    workspace = Workspace(repository, approve)
    read = workspace.call("read_file", {"path": name, "start": 2})
    path.write_bytes(b"# changed without touching the target\r\nvalue = 1\r\n")
    with pytest.raises(ValueError, match="read snapshot is stale"):
        workspace.call(
            "edit_file",
            {"path": name, "old": "value = 1", "new": "value = 2", "snapshot": read["snapshot"]},
        )
    approve.assert_not_called()


def test_batch_refuses_outside_paths_and_rechecks_all_files_after_approval(repository):
    for name in ("a.py", "b.py"):
        (repository / name).write_bytes(b"value = 1\n")

    def change_on_approval(_):
        (repository / "b.py").write_bytes(b"external\n")
        return True

    approve = Mock(side_effect=change_on_approval)
    workspace = Workspace(repository, approve)
    first = {"path": "a.py", "old": "1", "new": "2"}
    outside = {"path": "../outside.py", "old": "1", "new": "2"}
    with pytest.raises(ValueError, match="workspace-relative"):
        workspace.call("edit_files", {"changes": [first, outside]})
    approve.assert_not_called()
    second = {**first, "path": "b.py"}
    result = workspace.registry.execute(
        ToolCall(tool="edit_files", arguments={"changes": [first, second]})
    )
    assert result.status == "execution_error" and result.data["status"] == "not_applied"
    assert result.data["reviewPaths"] == ["b.py"]
    assert result.data["restoredPaths"] == []
    assert (repository / "a.py").read_bytes() == b"value = 1\n"
    assert (repository / "b.py").read_bytes() == b"external\n"


def test_batch_receipt_does_not_overwrite_concurrent_changes(repository, monkeypatch):
    names = ["first.py", "中文.py", "later.py", "untouched.py"]
    for name in names:
        (repository / name).write_bytes(b"# header\r\nvalue = 1\r\n")
    workspace = Workspace(repository, lambda _: True)
    publish = workspace.publish

    def fail_later(path, before, after):
        if path == "later.py":
            (repository / "中文.py").write_bytes(b"external edit\r\n")
            raise PermissionError("file locked")
        publish(path, before, after)

    monkeypatch.setattr(workspace, "publish", fail_later)
    changes = [{"path": name, "old": "value = 1", "new": "value = 2"} for name in names]
    result = workspace.registry.execute(ToolCall(tool="edit_files", arguments={"changes": changes}))
    assert result.status == "execution_error"
    assert result.data["status"] == "partial" and result.data["failedPath"] == "later.py"
    assert result.data["restoredPaths"] == ["first.py"]
    assert result.data["reviewPaths"] == ["中文.py"]
    assert result.data["notWrittenPaths"] == ["later.py", "untouched.py"]
    assert result.data["locations"][0]["startLine"] == 2
    assert (repository / "中文.py").read_bytes() == b"external edit\r\n"
    assert (repository / "first.py").read_bytes() == b"# header\r\nvalue = 1\r\n"


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows file sharing modes")
def test_windows_open_handle_blocks_second_replace_and_rolls_back_first(repository):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    open_file.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    first, second = "first.py", "占用.py"
    for name in (first, second):
        (repository / name).write_bytes(b"value = 1\r\n")
    # Open the second file for read and explicitly withhold sharing for deletion/rename.
    handle = open_file(str(repository / second), 0x80000000, 1, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        workspace = Workspace(repository, lambda _: True)
        edits = [{"path": name, "old": "1", "new": "2"} for name in (first, second)]
        result = workspace.registry.execute(
            ToolCall(tool="edit_files", arguments={"changes": edits})
        )
        assert result.status == "execution_error"
        assert result.data["status"] == "rolled_back"
        assert result.data["failedPath"] == second
        assert result.data["restoredPaths"] == [first]
        assert result.data["reviewPaths"] == []
    finally:
        kernel.CloseHandle(handle)
    assert (
        (repository / first).read_bytes() == (repository / second).read_bytes() == b"value = 1\r\n"
    )


def test_cli_search_diff_batch_edit_and_verify(repository, monkeypatch):
    names = ["a.py", "模块.py"]
    for name in names:
        (repository / name).write_bytes(b"# header\r\nvalue = 0\r\n")
    git(repository, "add", "--", *names)
    for name in names:
        (repository / name).write_bytes(b"# header\r\nvalue = 1\r\n")
    (repository / "verify.py").write_text(
        "from pathlib import Path\n"
        "assert all(p.read_bytes() == b'# header\\r\\nvalue = 2\\r\\n' "
        "for p in Path('.').glob('*.py') if p.name != 'verify.py')\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MERCURY_LLM_PROVIDER", "ollama")
    approval = Mock(return_value=True)
    monkeypatch.setattr(cli, "approve", approval)
    seen = []

    def call(name, **arguments):
        return json.dumps({"tool": name, "arguments": arguments})

    responses = iter(
        [
            call("search", query="value = 1"),
            call("git_diff", path=names[1]),
            "Located both occurrences in tracked files.",
            call("read_file", path=names[0]),
            call("read_file", path=names[1]),
        ]
    )

    def complete(self, messages, on_delta=None):
        last = messages[-1]["content"]
        if last.startswith('{"toolResult"'):
            seen.append(json.loads(last))
        response = next(responses, None)
        if response is not None:
            return response
        receipt = seen[-1]
        if receipt["toolResult"] == "read_file":
            snapshots = {
                row["data"]["path"]: row["data"]["snapshot"]
                for row in seen
                if row["toolResult"] == "read_file"
            }
            return call(
                "edit_files",
                changes=[
                    {
                        "path": name,
                        "old": "value = 1",
                        "new": "value = 2",
                        "snapshot": snapshots[name],
                    }
                    for name in names
                ],
            )
        if receipt["toolResult"] == "edit_files":
            return call("run_command", argv=[sys.executable, "verify.py"])
        return "Verified both changes."

    monkeypatch.setattr(ModelAdapter, "complete", complete)
    options = ["--workspace", str(repository), "--no-save", "--no-stream"]
    assert cli.main([*options, "--plan", "Locate the issue and review the diff."]) == 0
    approval.assert_not_called()
    assert [hit["path"] for hit in seen[0]["data"]["matches"]] == names
    assert seen[1]["data"]["locations"][0]["path"] == names[1]
    assert cli.main([*options, "--act", "Edit both files and verify."]) == 0
    assert approval.call_count == 2
    preview = approval.call_args_list[0].args[0]
    assert all(f"{name}:2" in preview for name in names)
    edit_result = seen[-2]["data"]
    assert edit_result["paths"] == names
    assert [item["startLine"] for item in edit_result["locations"]] == [2, 2]
    assert seen[-1]["data"]["exitCode"] == 0
