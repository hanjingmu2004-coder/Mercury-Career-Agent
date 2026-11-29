"""Agent Skills-inspired discovery and restricted declarative recipe compilation."""

import json
import re
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mercury.execution.runtime import HarnessError, digest

ROOT = Path(__file__).with_name("bundles").resolve()
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


class RecipeStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    tool: str
    label: str
    arguments: dict
    requires: list[dict] = Field(default_factory=list)


class Recipe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str
    inputs: list[str]
    tools: list[str]
    steps: list[RecipeStep] = Field(min_length=1, max_length=6)
    output: str
    resources: list[str] = Field(default_factory=list, max_length=8)


class SkillRegistry:
    def __init__(self, store, hub, root=ROOT):
        self.store = store
        self.hub = hub
        self.root = Path(root).resolve()
        self.index = {}
        for folder in sorted(self.root.iterdir()):
            if (
                not folder.is_dir()
                or not NAME.fullmatch(folder.name)
                or folder.resolve().parent != self.root
            ):
                continue
            self.index[folder.name] = self._metadata(folder.name)

    def _file(self, name, filename):
        if (
            not NAME.fullmatch(name)
            or len(name) > 64
            or filename not in ("SKILL.md", "workflow.json")
        ):
            raise HarnessError("Unknown skill resource.", 404)
        folder = (self.root / name).resolve()
        path = (folder / filename).resolve()
        if folder.parent != self.root or path.parent != folder or not path.is_file():
            raise HarnessError("Unknown skill resource.", 404)
        if path.stat().st_size > 24000:
            raise HarnessError("Skill exceeds resource budget.", 422)
        return path

    def _metadata(self, name):
        # Read only the bounded frontmatter on discovery. The instructions are loaded on selection.
        path = self._file(name, "SKILL.md")
        with path.open(encoding="utf-8") as stream:
            if stream.readline().strip() != "---":
                raise HarnessError("Invalid skill frontmatter.", 422)
            lines = []
            for _ in range(24):
                line = stream.readline()
                if line.strip() == "---":
                    break
                if not line or len(line) > 1500:
                    raise HarnessError("Invalid skill frontmatter.", 422)
                lines.append(line)
            else:
                raise HarnessError("Skill metadata exceeds budget.", 422)
        header = "".join(lines)
        title = re.search(r"^name: *(\S+)\s*$", header, re.M)
        desc = re.search(r"^description: *(.+)$", header, re.M)
        version = re.search(r'^  version: *"([0-9]+\.[0-9]+\.[0-9]+)"\s*$', header, re.M)
        if (
            not title
            or title.group(1) != name
            or not desc
            or not 1 <= len(desc.group(1).strip()) <= 1024
            or not version
        ):
            raise HarnessError("Invalid skill metadata.", 422)
        return {"name": name, "description": desc.group(1).strip(), "version": version.group(1)}

    def catalog(self, user_id):
        state = self.store.read(user_id)
        return [
            {**meta, "enabled": state["skillPolicy"].get(name, True)}
            for name, meta in self.index.items()
        ]

    def load(self, name):
        if name not in self.index:
            raise HarnessError("Skill not found.", 404)
        meta = self._metadata(name)
        text = self._file(name, "SKILL.md").read_text(encoding="utf-8")
        instructions = text.split("---", 2)[2].strip()
        if not instructions or len(instructions) > 10000:
            raise HarnessError("Invalid skill instructions.", 422)
        raw = self._file(name, "workflow.json").read_text(encoding="utf-8")
        try:
            recipe = Recipe.model_validate_json(raw)
        except ValidationError as exc:
            raise HarnessError("Invalid skill workflow manifest.", 422) from exc
        if recipe.version != meta["version"] or len(set(recipe.inputs)) != len(recipe.inputs):
            raise HarnessError("Skill version or inputs are invalid.", 422)
        if set(recipe.tools) != {s.tool for s in recipe.steps} or any(
            t not in self.hub.specs and t != "human.submission" for t in recipe.tools
        ):
            raise HarnessError("Skill declares unregistered tools.", 403)
        seen = set()
        for step in recipe.steps:
            if not NAME.fullmatch(step.key) or step.key in seen:
                raise HarnessError("Duplicate or invalid recipe step.", 422)
            for value in [*step.arguments.values(), *step.requires]:
                if isinstance(value, dict):
                    if (
                        set(value) == {"input"}
                        and isinstance(value["input"], str)
                        and value["input"] in recipe.inputs
                    ):
                        continue
                    if (
                        set(value) == {"step"}
                        and isinstance(value["step"], str)
                        and value["step"] in seen
                    ):
                        continue
                    raise HarnessError("Invalid skill reference.", 422)
                if not isinstance(value, str):
                    raise HarnessError("Unsupported skill argument.", 422)
            seen.add(step.key)
        if recipe.output not in seen:
            raise HarnessError("Skill output is not defined.", 422)
        resource_hashes = [
            digest(self._resource_path(name, resource).read_text(encoding="utf-8"))
            for resource in recipe.resources
        ]
        return {
            **meta,
            "instructions": instructions,
            "recipe": recipe,
            "digest": digest(text + "\n" + raw + "\n" + json.dumps(resource_hashes)),
        }

    def _resource_path(self, name, resource):
        if not re.fullmatch(r"(references|assets)/[a-z0-9-]+\.md", resource):
            raise HarnessError("Invalid skill resource.", 404)
        folder = (self.root / name).resolve()
        path = (folder / resource).resolve()
        if (
            folder.parent != self.root
            or path.parent.parent != folder
            or not path.is_file()
            or path.stat().st_size > 12000
        ):
            raise HarnessError("Invalid skill resource.", 404)
        return path

    def resource(self, name, resource):
        skill = self.load(name)
        if resource not in skill["recipe"].resources:
            raise HarnessError("Resource is not declared.", 404)
        return self._resource_path(name, resource).read_text(encoding="utf-8")

    def enabled(self, state, name):
        return name in self.index and state["skillPolicy"].get(name, True)

    def activate(self, state, name, inputs, add, activations, suffix=""):
        if not self.enabled(state, name):
            raise HarnessError("Skill disabled.", 403)
        skill = self.load(name)
        recipe = skill["recipe"]
        if set(inputs) != set(recipe.inputs):
            raise HarnessError("Skill inputs do not match recipe.", 422)
        outputs = {}
        ids = []

        def resolve(value):
            if isinstance(value, dict):
                return inputs[value["input"]] if "input" in value else outputs[value["step"]]
            return value

        for step in recipe.steps:
            args = {key: resolve(value) for key, value in step.arguments.items()}
            deps = [resolve(value) for value in step.requires]
            if any(not isinstance(dep, dict) or set(dep) != {"$evidence"} for dep in deps):
                raise HarnessError("Skill prerequisite must reference evidence.", 422)
            # Validate actual argument shape now, and again at execution after evidence resolution.
            if step.tool == "human.submission":
                if set(args) != {"applicationId"} or not isinstance(
                    args["applicationId"], (str, dict)
                ):
                    raise HarnessError("Invalid human checkpoint contract.", 422)
            else:
                probe = {
                    key: (
                        "pending-evidence"
                        if isinstance(value, dict) and set(value) == {"$evidence"}
                        else value
                    )
                    for key, value in args.items()
                }
                try:
                    self.hub.tools.registry[step.tool].schema.model_validate(probe)
                except ValidationError as exc:
                    raise HarnessError("Skill tool contract mismatch.", 422) from exc
            result = add(
                step.tool,
                args,
                step.label + suffix,
                [dep["$evidence"] for dep in deps],
                {"name": name, "version": skill["version"], "digest": skill["digest"]},
            )
            outputs[step.key] = result
            ids.append(result["$evidence"])
        activations.append(
            {"name": name, "version": skill["version"], "digest": skill["digest"], "steps": ids}
        )
        return outputs[recipe.output]

    def check_step(self, state, step):
        pin = step.get("skill")
        if not pin:
            return  # old persisted plans retain the existing tool contract
        if not self.enabled(state, pin["name"]):
            raise HarnessError("Skill disabled; create a new plan.", 403)
        current = self.load(pin["name"])
        if (
            current["digest"] != pin["digest"]
            or current["version"] != pin["version"]
            or step["tool"] not in current["recipe"].tools
        ):
            raise HarnessError("Skill changed; create a new plan.", 409)

    def policy(self, user_id, name, enabled):
        if name not in self.index:
            raise HarnessError("Skill not found.", 404)

        def update(state):
            state["skillPolicy"][name] = enabled
            if not enabled:
                affected = {
                    p["id"]
                    for p in state["plans"]
                    if any((s.get("skill") or {}).get("name") == name for s in p["steps"])
                }
                for grant in state["executionGrants"]:
                    if grant["planId"] in affected and grant["status"] == "active":
                        grant["status"] = "revoked"
            return {"name": name, "enabled": enabled}

        return self.store.mutate(user_id, update)
