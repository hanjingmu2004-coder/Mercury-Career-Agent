"""Registry and budgeted model catalog for workspace tools."""

import json
from typing import Callable

from mercury.services.tools.orchestration import execute_tool
from mercury.tools.contracts import ToolCall, ToolSpec


def prompt_schema(value):
    if isinstance(value, list):
        return [prompt_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        key: (
            {name: prompt_schema(schema) for name, schema in item.items()}
            if key in ("properties", "$defs")
            else prompt_schema(item)
        )
        for key, item in value.items()
        if key not in ("title", "additionalProperties") and not (key == "default" and item is None)
    }


class ToolRegistry:
    def __init__(self, specs: dict[str, ToolSpec], approve: Callable[[str], bool]):
        self.specs = specs
        self.approve = approve

    def catalog(self, plan_only=False, external_budget=None):
        catalog = {}
        for name, spec in self.specs.items():
            if plan_only and not spec.plan_allowed:
                continue
            fields = (
                spec.schema
                if isinstance(spec.schema, dict)
                else prompt_schema(spec.schema.model_json_schema())
            )
            entry = {"description": spec.handler.__doc__, "input": fields}
            if isinstance(spec.schema, dict) and external_budget is not None:
                size = len(
                    json.dumps({name: entry}, ensure_ascii=False, separators=(",", ":")).encode(
                        "utf-8"
                    )
                )
                if size > external_budget:
                    continue
                external_budget -= size
            catalog[name] = entry
        return catalog

    def execute(self, request: ToolCall, **options):
        return execute_tool(self.specs, self.approve, request, **options)
