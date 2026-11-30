from subprocess import CompletedProcess

from mercury.services.dependency_sandbox import DependencySandbox
from mercury.tools.contracts import ToolCall
from mercury.tools.workspace import Workspace


def test_dependency_sandbox_is_opt_in_and_only_accepts_package_names(tmp_path, monkeypatch):
    def unexpected_approval(_):
        raise AssertionError("Explicit sandbox mode should not request individual approval")

    workspace = Workspace(tmp_path, unexpected_approval)
    request = ToolCall(tool="sandbox_install_python", arguments={"name": "pygame"})
    assert workspace.registry.execute(request).status == "unknown_tool"

    sandbox = DependencySandbox()
    sandbox.register(workspace)
    calls = []
    monkeypatch.setattr(sandbox, "run", lambda *argv: calls.append(argv) or {"exitCode": 0})
    assert workspace.registry.execute(request, plan_only=True).status == "mode_blocked"
    invalid = ToolCall(tool=request.tool, arguments={"name": "https://example.com/pkg"})
    assert workspace.registry.execute(invalid).status == "invalid_arguments"
    assert not calls
    assert workspace.registry.execute(request).status == "completed"
    assert calls[0][-2:] == ("--", "pygame")
    assert "--only-binary=:all:" in calls[0]


def test_sandbox_reuses_within_task_and_allocates_again_after_close(monkeypatch):
    sandbox = DependencySandbox()
    directories = iter((b"/tmp/mercury-deps.12345678\n", b"/tmp/mercury-deps.87654321\n"))
    commands = []

    def wsl(*args, **kwargs):
        commands.append(args)
        return CompletedProcess(args, 0, next(directories) if args[0] == "mktemp" else b"", b"")

    monkeypatch.setattr(sandbox, "wsl", wsl)
    sandbox.run("offline", "test")
    first = sandbox.directory
    sandbox.run("offline", "test")
    assert sandbox.directory == first
    sandbox.close()
    assert sandbox.directory is None
    sandbox.run("offline", "test")
    assert sandbox.directory != first
    sandbox.close()
    assert sum(command[0] == "mktemp" for command in commands) == 2
