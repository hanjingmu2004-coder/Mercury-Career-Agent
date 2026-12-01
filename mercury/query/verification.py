"""Conservatively classify commands that can yield a verification receipt."""

import re
import shlex

from mercury.tools.node_launchers import node_runner_name

SCRIPT = re.compile(r"(?:test|check|lint|typecheck|validate|verify|build|smoke)(?::[\w.-]+)*")
PY_CHECK = re.compile(r"(?:verify|validate|check|test(?:_\w+)?)\.py")
RUNNERS = {"pytest", "vitest", "jest", "tsc", "eslint", "ruff", "mypy", "pyright", "biome"}
INFO_FLAGS = {
    "--help", "-h", "--version", "-v", "--showconfig", "--show-config", "--list",
    "--listfilesonly", "--listtests", "--collect-only", "--co", "--watch", "--watchall",
    "--init", "--dry-run", "--fix", "--write", "--update", "-u", "--nocheck", "--passwithnotests",
}


def command_name(path):
    return re.split(r"[/\\]", path)[-1].lower().removesuffix(".exe").removesuffix(".cmd")


def verification_command(argv):
    if not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv):
        return False
    name = command_name(argv[0])
    args = argv[1:]
    if name in {"bash", "sh"}:
        return len(args) == 2 and args[0] in {"-lc", "-c"} and verification_chain(args[1])
    return verification_argv(name, args)


def verification_chain(source):
    # Only recognize simple commands joined by &&, whose final exit status covers every step.
    if any(char in source for char in "$`\n\r;|<>()#"):
        return False
    try:
        lexer = shlex.shlex(source, posix=True, punctuation_chars="&")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:
        return False
    segment = []
    for token in [*tokens, "&&"]:
        if token == "&&":
            if not segment or not verification_argv(command_name(segment[0]), segment[1:]):
                return False
            segment = []
        elif "&" in token:
            return False
        else:
            segment.append(token)
    return True


def verification_argv(name, args):
    if any(arg.split("=", 1)[0].lower() in INFO_FLAGS for arg in args):
        return False
    if name in RUNNERS:
        return (name not in {"ruff", "biome"} or bool(args and args[0] in {"check", "lint"})) and (
            name not in {"vitest", "jest"} or bool(args and (args[0] == "run" or name == "jest"))
        )
    if name in {"npm", "pnpm", "yarn", "bun"} and args:
        script = args[1] if len(args) > 1 and args[0] in {"run", "run-script"} else args[0]
        return bool(SCRIPT.fullmatch(script)) and (args[0] in {"run", "run-script"} or script == "test")
    if name == "npx":
        if args and args[0] == "--no-install":
            args = args[1:]
        return bool(args and command_name(args[0]) in RUNNERS and verification_argv(command_name(args[0]), args[1:]))
    if name in {"python", "python3", "py"} and args:
        if args[0] == "-m":
            return len(args) > 1 and args[1] in {"pytest", "unittest"}
        return bool(PY_CHECK.fullmatch(command_name(args[0])))
    if name == "node":
        runner = node_runner_name(args[0]) if args else None
        if runner:
            return verification_argv(runner, args[1:])
        return bool(args and (args[0] == "--test" or (args[0] == "--check" and len(args) == 2)))
    if name in {"go", "cargo", "dotnet"}:
        return bool(args and args[0] in {"test", "build", "check"})
    return False
