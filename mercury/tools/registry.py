"""Registry and budgeted model catalog for workspace tools."""

import json
from concurrent.futures import ThreadPoolExecutor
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

    def execute_batch(self, requests: list[ToolCall], *, max_workers=4, on_result=None, **options):
        """Run explicitly safe adjacent reads concurrently, preserving result order.

        Execution callbacks and traces may share mutable session state, so batches
        using them run serially. The optional result callback runs on the caller
        thread, in request order, after each parallel group has finished.
        """
        if max_workers < 1:
            raise ValueError("max_workers must be positive.")
        requests = list(requests)
        results = []
        pending = []
        parallel = not any(value is not None and value is not False for key, value in options.items()
                           if key != "plan_only")

        def record(result):
            results.append(result)
            if on_result is not None:
                on_result(result)

        def flush():
            if not pending:
                return
            if len(pending) == 1:
                record(self.execute(pending[0], **options))
            else:
                with ThreadPoolExecutor(max_workers=min(max_workers, len(pending))) as executor:
                    for result in executor.map(lambda request: self.execute(request, **options), pending):
                        record(result)
            pending.clear()

        for request in requests:
            spec = self.specs.get(request.tool)
            safe = parallel and spec is not None and spec.concurrency_safe is True and not spec.prepare_action
            if safe:
                try:
                    if spec.validate:
                        spec.validate(request.arguments)
                    else:
                        spec.schema.model_validate(request.arguments)
                except Exception:
                    safe = False
            if safe:
                pending.append(request)
            else:
                flush()
                record(self.execute(request, **options))
        flush()
        return results
