"""MCP-inspired tool discovery and approval gateway for the authenticated FastAPI app.

This is an internal HTTP API inspired by MCP tools/list and tools/call, not a
standards-compliant MCP transport server. An MCP transport can wrap this hub later.
"""

from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from typing import Callable
from pydantic import BaseModel, Field, ValidationError
from mercury.execution.runtime import HarnessError, now, uid, digest
from mercury.governance.policy import record, require_approval
from mercury.verification.checks import match
from mercury.tooling.web import WebTools, public_job_url
from mercury.tooling.career import Tool
from mercury import contracts as S
from mercury.governance.hooks import Phase
from mercury.execution.sandbox import isolated_match
import json


class Empty(S.Input):
    pass


class Receipt(BaseModel):
    id: str
    tool: str
    data: dict
    createdAt: str


class SearchOutput(BaseModel):
    query: str
    results: list[dict]
    provider: str
    retrievedAt: str
    untrusted: bool
    answer: str = ""
    citations: list[dict] = Field(default_factory=list)


class PageOutput(BaseModel):
    url: str
    title: str
    text: str
    retrievedAt: str
    untrusted: bool


class FillOutput(BaseModel):
    draftId: str
    url: str
    filled: list[str]
    unresolved: list[str]
    externalSubmitted: bool = Field(False)
    mode: str


@dataclass(frozen=True)
class Spec:
    name: str
    title: str
    description: str
    category: str
    read_only: bool
    external: bool = False
    output: type = Receipt


class ToolHub:
    def __init__(self, store, settings, tools, memory, web=None):
        self.store = store
        self.settings = settings
        self.tools = tools
        self.memory = memory
        self.web = web or WebTools(store, settings)
        self.specs = {}
        self.hooks = None
        self.sandbox = None
        for name, title, description in [
            ("resumes/generate", "Generate master resume", "Build resume from verified profile."),
            ("resumes/tailor", "Tailor resume", "Create a job-specific immutable resume version."),
            (
                "applications",
                "Create application draft",
                "Associate job and exact resume snapshot.",
            ),
            (
                "interviews",
                "Generate interview guide",
                "Prepare based on application resume snapshot.",
            ),
        ]:
            self.specs[name] = Spec(name, title, description, "career", False)

        def register(
            name,
            title,
            description,
            category,
            schema,
            handler,
            read_only=True,
            external=False,
            output=None,
        ):
            self.specs[name] = Spec(
                name, title, description, category, read_only, external, output or Receipt
            )

            def execute(user_id, args):
                data = handler(user_id, args)
                if output:
                    data = output.model_validate(data).model_dump()
                if not isinstance(data, dict):
                    raise HarnessError("Tool output is not structured.", 502)
                item = {"id": uid(), "tool": name, "data": data, "createdAt": now()}
                Receipt.model_validate(item)
                return self.store.mutate(
                    user_id, lambda s: (s["toolResults"].append(item), item)[1]
                )

            tools.registry[name] = Tool(name, schema, execute, True)

        register(
            "web.search",
            "Internet search",
            "Search public current information with sources. Only the explicitly approved query is sent outside the machine.",
            "web",
            S.WebSearch,
            self.web.search,
            external=True,
            output=SearchOutput,
        )
        register(
            "web.page.read",
            "Read recruitment page",
            "Read bounded plain text from explicitly approved HTTPS recruitment hosts; no redirects.",
            "web",
            S.PageRead,
            self.web.read,
            external=True,
            output=PageOutput,
        )
        register(
            "web.form.prepare",
            "Prepare application form",
            "Create an editable local field draft tied to an immutable resume snapshot.",
            "browser",
            S.FormPrepare,
            self.web.prepare,
            read_only=False,
        )
        register(
            "web.form.fill",
            "Fill browser preview",
            "Open isolated, visible static form, enter approved contact fields offline; never submit, upload, or sign in.",
            "browser",
            S.FormFill,
            self.web.fill,
            read_only=False,
            external=True,
            output=FillOutput,
        )
        register(
            "jobs.search",
            "Search jobs",
            "Search saved jobs and configured job provider, rank against an optional resume.",
            "career",
            S.JobSearch,
            lambda u, b: tools.search(u, b.q, b.location, b.resumeId),
            external=bool(settings.job_url),
        )
        register(
            "resumes.match",
            "Match resume to job",
            "Calculate transparent keyword overlap for selected records.",
            "career",
            S.ResumeMatch,
            self._match,
        )
        register(
            "memory.recall",
            "Recall verified memory",
            "Recall approved, source-verified career facts with Mem0/SQLite.",
            "memory",
            S.MemorySearch,
            self._memory,
        )
        register(
            "profile.read",
            "Read career profile",
            "Read current account profile; do not transmit externally.",
            "data",
            Empty,
            lambda u, b: {"profile": store.read(u)["profile"]},
        )
        for name, collection in [
            ("resumes.list", "resumes"),
            ("jobs.list", "jobs"),
            ("applications.list", "applications"),
        ]:
            register(
                name,
                "List " + collection,
                "List account-scoped record metadata, not full documents.",
                "data",
                Empty,
                lambda u, b, c=collection: {
                    "items": [
                        {
                            k: v
                            for k, v in r.items()
                            if k not in ("content", "description", "resumeSnapshot")
                        }
                        for r in store.read(u)[c][-50:]
                    ]
                },
            )

    def _match(self, u, b):
        s = self.store.read(u)
        r = record(s, "resumes", b.resumeId)
        j = record(s, "jobs", b.jobId)
        result = isolated_match(r["content"], j["description"] + " " + j["title"])
        if result != match(r, j):
            raise HarnessError("Isolated worker result failed verification.", 502)
        return {"resumeId": r["id"], "jobId": j["id"], **result}

    def _memory(self, u, b):
        cfg = self.memory.settings(u)
        return (
            self.memory.long_context(u, b.query, cfg["longBudget"])
            if cfg["longEnabled"]
            else {"facts": [], "disabled": True}
        )

    def available(self, name):
        if name == "web.search":
            return self.settings.web_search_configured
        if name == "web.form.fill":
            return self.settings.browser_enabled
        return True

    def resolve(self, name):
        return next((k for k in self.specs if k == name or k.replace("/", ".") == name), None)

    def descriptors(self, user_id):
        state = self.store.read(user_id)
        out = []
        for k, s in self.specs.items():
            schema = self.tools.registry[k].schema.model_json_schema()
            output = (
                Receipt.model_json_schema()
                if "." in k
                else {
                    "type": "object",
                    "required": ["id"],
                    "properties": {"id": {"type": "string"}},
                }
            )
            if "." in k and s.output is not Receipt:
                output["properties"]["data"] = s.output.model_json_schema()
            out.append(
                {
                    "name": k.replace("/", "."),
                    "internalName": k,
                    "title": s.title,
                    "description": s.description,
                    "category": s.category,
                    "inputSchema": schema,
                    "outputSchema": output,
                    "schema": schema,
                    "annotations": {
                        "readOnlyHint": s.read_only,
                        "destructiveHint": False,
                        "idempotentHint": False,
                        "openWorldHint": s.external,
                    },
                    "approvalRequired": True,
                    "executionProfile": self.sandbox.profile(k) if self.sandbox else None,
                    "available": self.available(k),
                    "enabled": state["toolPolicy"].get(k, True),
                }
            )
        return out

    @staticmethod
    def check_budget(state):
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=1)
        count = sum(
            1
            for run in state["runs"]
            for event in run.get("events", [])
            if event.get("type") == "tool.started" and datetime.fromisoformat(event["at"]) > cutoff
        )
        if count >= 15:
            raise HarnessError("Tool execution budget exhausted. Wait one minute.", 429)

    def check(self, user_id, name):
        if name not in self.specs:
            raise HarnessError("Tool not registered.", 404)
        if not self.available(name):
            raise HarnessError("Tool provider is not configured.", 503)
        if not self.store.read(user_id)["toolPolicy"].get(name, True):
            raise HarnessError("Tool disabled by account policy.", 403)

    def policy(self, user_id, b):
        name = self.resolve(b.name)
        if not name:
            raise HarnessError("Tool not registered.", 404)

        def update(s):
            s["toolPolicy"][name] = b.enabled
            if not b.enabled:
                for grant in s["executionGrants"]:
                    if grant["status"] == "active" and any(
                        item["tool"] == name for item in grant["scope"]
                    ):
                        grant["status"] = "revoked"
            return {"name": name, "enabled": b.enabled}

        result = self.store.mutate(user_id, update)
        if self.hooks:
            self.hooks.emit(user_id, Phase.POLICY_CHANGED, name)
        return result

    def prepare(self, user_id, b):
        name = self.resolve(b.name)
        if not name:
            raise HarnessError("Tool not registered.", 404)
        self.check(user_id, name)
        tool = self.tools.registry[name]
        try:
            args = tool.schema.model_validate(b.arguments).model_dump()
        except ValidationError:
            raise HarnessError("Tool arguments do not conform to inputSchema.", 422)
        if name == "web.page.read":
            public_job_url(args["url"], self.settings.web_hosts)
        if name == "web.form.fill":
            draft = record(self.store.read(user_id), "formDrafts", args["draftId"])
            public_job_url(draft["url"], self.settings.web_hosts)
            preview = {
                "destination": draft["url"],
                "fields": draft["fields"],
                "resumeId": draft["resumeId"],
                "externalSubmitted": False,
            }
        else:
            preview = args
        token = {
            "id": uid(),
            "name": name,
            "arguments": args,
            "preview": preview,
            "status": "pending",
            "createdAt": now(),
            "expiresAt": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
        }
        result = self.store.mutate(user_id, lambda s: (s["toolApprovals"].append(token), token)[1])
        if self.hooks:
            self.hooks.emit(user_id, Phase.APPROVAL_REQUESTED, name, token["id"])
        return result

    def call(self, user_id, b, harness):
        require_approval(b.confirmed)
        if self.hooks:
            self.hooks.emit(
                user_id, Phase.PERMISSION, "toolhub.call", b.approvalId, confirmed=b.confirmed
            )

        def claim(s):
            p = record(s, "toolApprovals", b.approvalId)
            if p["status"] != "pending" or datetime.fromisoformat(p["expiresAt"]) <= datetime.now(
                timezone.utc
            ):
                raise HarnessError("Approval is consumed or expired.", 409)
            if not s["toolPolicy"].get(p["name"], True) or not self.available(p["name"]):
                raise HarnessError("Tool disabled or unavailable.", 403)
            cutoff = datetime.now(timezone.utc) - timedelta(minutes=1)
            recent = [
                x
                for x in s["toolApprovals"]
                if x.get("claimedAt") and datetime.fromisoformat(x["claimedAt"]) > cutoff
            ]
            if len(recent) >= 15:
                raise HarnessError("Tool request budget exhausted. Wait one minute.", 429)
            p["status"] = "running"
            p["claimedAt"] = now()
            return p

        p = self.store.mutate(user_id, claim)
        try:
            args = self.tools.registry[p["name"]].schema.model_validate(p["arguments"])
            result = harness.direct(user_id, p["name"], args)
        except Exception as exc:
            self.store.mutate(
                user_id,
                lambda s: record(s, "toolApprovals", b.approvalId).update(
                    status="failed", errorType=type(exc).__name__
                ),
            )
            raise
        self.store.mutate(
            user_id,
            lambda s: record(s, "toolApprovals", b.approvalId).update(
                status="completed", resultId=result["id"]
            ),
        )
        return {
            "content": [{"type": "text", "text": "Tool completed; inspect structuredContent."}],
            "structuredContent": result,
            "isError": False,
        }
