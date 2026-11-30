"""Wheel-only Python dependency installs in an isolated WSL namespace."""

import os
import re
import subprocess

from pydantic import BaseModel, ConfigDict, Field

from mercury.tools.contracts import PreparedAction, ToolExecutionError, ToolSpec


class Package(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")


class Module(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,79}$")


_RUN = r'''
set -eu
deps=$1
mode=$2
shift 2
runner="$HOME/.local/bin/mercury-bwrap"
if [ ! -x "$runner" ]; then runner=$(command -v bwrap); fi
if [ "$mode" = install ]; then
    set -- --share-net --bind "$deps" /deps \
        --ro-bind /etc/resolv.conf /etc/resolv.conf --ro-bind /etc/ssl/certs /etc/ssl/certs "$@"
else
    set -- --ro-bind "$deps" /deps "$@"
fi
exec "$runner" --unshare-all --die-with-parent --new-session \
    --ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
    --dev /dev --proc /proc --tmpfs /tmp --dir /etc --clearenv \
    --setenv HOME /tmp --setenv PATH /usr/bin --chdir /tmp "$@"
'''


class DependencySandbox:
    def __init__(self):
        self.directory = None

    @staticmethod
    def wsl(*argv, timeout=120):
        env = {key: value for key, value in os.environ.items()
               if key.upper() not in {"DEEPSEEK_API_KEY", "MERCURY_LLM_API_KEY", "WSLENV"}}
        return subprocess.run(
            ["wsl.exe", "--exec", *argv], env=env, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=timeout, check=False,
        )

    def register(self, workspace):
        workspace.registry.specs["sandbox_install_python"] = ToolSpec(
            Package, self.install, prepare_action=True
        )
        workspace.registry.specs["sandbox_check_python"] = ToolSpec(
            Module, self.check_import, prepare_action=True
        )

    def run(self, mode, *command):
        if self.directory is None:
            result = self.wsl("mktemp", "-d", "/tmp/mercury-deps.XXXXXXXX", timeout=20)
            directory = result.stdout.decode("utf-8", "replace").strip()
            if result.returncode or not re.fullmatch(r"/tmp/mercury-deps\.[A-Za-z0-9]{8}", directory):
                raise ValueError("Could not allocate the WSL dependency sandbox.")
            self.directory = directory
        result = self.wsl("/bin/sh", "-c", _RUN, "mercury", self.directory, mode, *command)
        output = (result.stdout or result.stderr)[-3000:].decode("utf-8", "replace")
        data = {"status": "completed", "exitCode": result.returncode, "output": output}
        if result.returncode:
            data["status"] = "failed"
            raise ToolExecutionError("Dependency sandbox operation failed.", data)
        return data

    def install(self, args):
        """Install a named PyPI wheel in the current task's Linux sandbox."""
        return PreparedAction(
            permission="allow",
            run=lambda: self.run(
                "install", "/usr/bin/python3", "-m", "pip", "--isolated", "install",
                "--disable-pip-version-check", "--no-input", "--no-cache-dir", "--only-binary=:all:",
                "--index-url", "https://pypi.org/simple", "--target", "/deps", "--", args.name,
            ),
        )

    def check_import(self, args):
        """Import a module from the sandbox with networking disabled."""
        return PreparedAction(
            permission="allow",
            run=lambda: self.run(
                "offline", "/usr/bin/python3", "-B", "-I", "-c",
                "import importlib,sys; sys.path.insert(0,'/deps'); importlib.import_module(sys.argv[1])",
                args.name,
            ),
        )

    def close(self):
        directory, self.directory = self.directory, None
        if not directory:
            return
        result = self.wsl(
            "/bin/sh", "-c",
            'test "$(realpath -- "$1")" = "$1" && rm -rf -- "$1"',
            "mercury", directory, timeout=20,
        )
        if result.returncode:
            raise OSError("Could not remove the WSL task sandbox.")
