"""Local skill discovery and explicit activation."""

from dataclasses import dataclass, replace
from pathlib import Path

from mercury.tools.workspace import Workspace


SKILL_ROOTS = (".mercury/skills", ".claude/skills")


@dataclass(frozen=True)
class Skill:
    name: str
    entry: Path
    workspace_root: Path
    text: str | None = None

    def instructions(self):
        return (
            self.text if self.text is not None else Workspace.load(self.entry).decode("utf-8-sig")
        )

    def resource(self, relative):
        path = Path(relative)
        if len(path.parts) < 2 or path.parts[0] != "references":
            raise ValueError("Skill resources must be relative paths under references/.")
        if not self.entry.is_relative_to(self.workspace_root):
            raise ValueError("External skill files do not grant access to adjacent resources.")
        scoped = self.entry.parent.relative_to(self.workspace_root) / path
        target = Workspace.confined_path(self.workspace_root, scoped)
        if not target.resolve().is_relative_to(self.entry.parent / "references"):
            raise ValueError("Skill resource resolves outside references/.")
        return target


def discover_skills(workspace):
    found = {}
    for relative in SKILL_ROOTS:
        try:
            root = workspace.path(relative)
            if not root.is_dir():
                continue
            entries = sorted(root.iterdir())
        except (OSError, ValueError):
            continue
        for directory in entries:
            if directory.name in found:
                continue
            try:
                path = workspace.path(f"{relative}/{directory.name}/SKILL.md")
                if path.is_file():
                    found[directory.name] = Skill(directory.name, path, workspace.root)
            except (OSError, ValueError):
                continue
    return found


def select_skill(workspace, selection):
    path = Path(selection).expanduser()
    if path.is_file() or path.anchor or len(path.parts) > 1 or path.suffix.lower() == ".md":
        entry = path.resolve(strict=True)
        skill = Skill(entry.parent.name, entry, workspace.root)
    else:
        return select_named_skill(workspace, selection)
    return replace(skill, text=skill.instructions())


def select_named_skill(workspace, name):
    skill = discover_skills(workspace).get(name)
    if skill is None:
        raise ValueError(
            "Unknown local skill. Use /skills or --list-skills to see available names."
        )
    return replace(skill, text=skill.instructions())
