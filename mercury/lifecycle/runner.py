"""L — plan, propose, approve, execute, verify and checkpoint a bounded run."""

from pydantic import ValidationError
from time import monotonic
import re
import json
from mercury.execution.runtime import HarnessError, uid, now
from mercury.governance.policy import record, require_approval
from mercury.observability.traces import new_run, event
from mercury.context.window import model_messages
from mercury.verification.checks import verify_tool_result
from mercury import contracts as S
from mercury.governance.hooks import Phase


class Harness:
    def __init__(self, store, tools, settings, memory=None):
        self.store = store
        self.tools = tools
        self.settings = settings
        self.memory = memory
        self.toolhub = None
        self.planner = None
        self.hooks = None
        self.sandbox = None
        self.skills = None
        self.compactor = None

    def hook(self, user_id, phase, operation, correlation_id="", **payload):
        if self.hooks:
            self.hooks.emit(user_id, phase, operation, correlation_id, **payload)

    def invoke(self, user_id, tool, args, run_id):
        """One execution boundary for Chat, Console, ToolHub and all planners."""
        try:
            self.hook(user_id, Phase.PRE_TOOL, tool.name, run_id, arguments=args)
            result = tool.run(user_id, args)
            if self.hooks:
                self.hook(
                    user_id, Phase.POST_TOOL, tool.name, run_id, arguments=args, result=result
                )
            else:
                verify_tool_result(self.store.read(user_id), tool.name, result, args)
            return result
        except Exception as exc:
            self.hook(user_id, Phase.TOOL_FAILURE, tool.name, run_id, errorType=type(exc).__name__)
            raise

    def planned_chat(self, user_id, body, state, thread):
        """Explicit planning intent creates a draft graph, never executes an action."""
        message = body.message
        lower = message.lower()
        objective = "full"
        if any(x in lower for x in ("web search", "search web", "search online", "联网搜索")):
            objective = "web_research"
        elif any(x in lower for x in ("master resume", "基础简历", "母版简历")) and not any(
            x in lower for x in ("apply", "application", "投递", "tailor", "定制")
        ):
            objective = "resume"
        elif any(
            x in lower for x in ("research", "discover", "search jobs", "寻找岗位", "搜索岗位")
        ) and not any(x in lower for x in ("apply", "application", "投递", "tailor", "简历")):
            objective = "research"
        elif any(x in lower for x in ("interview", "面试")) and not any(
            x in lower for x in ("apply", "application", "投递", "tailor", "简历")
        ):
            objective = "interview"
        elif any(x in lower for x in ("tailor", "定制简历")) and not any(
            x in lower for x in ("apply", "application", "投递", "interview", "面试")
        ):
            objective = "tailor"

        def selected(items, label):
            matches = [
                item for item in items if len(label(item)) > 2 and label(item).lower() in lower
            ]
            return matches or (items if len(items) == 1 else [])

        masters = selected([r for r in state["resumes"] if not r["jobId"]], lambda r: r["name"])
        jobs = selected(state["jobs"], lambda j: j["title"])
        applications = selected(
            state["applications"],
            lambda a: next((j["title"] for j in state["jobs"] if j["id"] == a["jobId"]), ""),
        )
        content = (
            "Open Agent Planning to select the exact resume, jobs or application for your plan."
        )
        plan = None
        try:
            if (
                len(masters) > 1
                or (
                    not masters
                    and len([r for r in state["resumes"] if not r["jobId"]]) > 1
                    and objective in ("tailor", "full")
                )
                or len(jobs) > 3
                or (objective == "interview" and len(applications) != 1)
            ):
                raise HarnessError("Ambiguous records.")
            plan = self.planner.create(
                user_id,
                S.PlanCreate(
                    goal=message[:2000],
                    objective=objective,
                    resumeId=masters[0]["id"] if masters else "",
                    jobIds=[j["id"] for j in jobs],
                    applicationId=applications[0]["id"] if len(applications) == 1 else "",
                    query=message[:200] if objective in ("research", "web_research") else "",
                ),
            )
            content = f"Created a ReWOO draft plan with {len(plan['steps'])} steps. Review dependencies, evidence and LATS reflections in Agent Planning. No actions have been executed."
        except HarnessError:
            pass
        run = new_run(thread["id"])
        run["status"] = "completed"
        event(
            run,
            "plan.created" if plan else "plan.selection_required",
            planId=plan["id"] if plan else None,
        )
        reply = {
            "role": "assistant",
            "content": content,
            "route": "planning",
            "createdAt": now(),
            "mode": "ReWOO planner",
            "runId": run["id"],
        }
        if plan:
            reply["planId"] = plan["id"]
        self.hook(user_id, Phase.PRE_RESPONSE, "chat.plan", run["id"], reply=reply)

        def save(s):
            t = record(s, "threads", body.threadId)
            t["messages"].extend([{"role": "user", "content": message, "createdAt": now()}, reply])
            if t["title"] == "New conversation":
                t["title"] = message[:45]
            s["runs"].append(run)
            return {"thread": t, "reply": reply}

        saved = self.store.mutate(user_id, save)
        self.hook(user_id, Phase.STOP, "chat.plan", run["id"])
        return saved

    def direct(self, user_id, name, args, capability=None):
        # The explicit, authenticated form submission supplies approval for a local tool.
        tool = self.tools.registry.get(name)
        if not tool:
            raise HarnessError("Unsupported tool.")
        run = new_run(None, name)
        if capability:
            if not self.sandbox:
                raise HarnessError("Capability broker unavailable.", 503)
            self.sandbox.validate_use(user_id, capability, name, args.model_dump())
        self.hook(user_id, Phase.PERMISSION, name, run["id"], confirmed=True)
        if self.toolhub and not self.hooks:
            self.toolhub.check(user_id, name)
        run["status"] = "running"
        run["steps"] = 1
        event(
            run,
            "approval.granted",
            source="capability" if capability else "console",
            grantId=capability["grantId"] if capability else None,
        )
        event(run, "tool.started", tool=name)

        def start(s):
            if self.toolhub:
                self.toolhub.check_budget(s)
            s["runs"].append(run)

        self.store.mutate(user_id, start)
        started = monotonic()
        try:
            if capability:
                self.sandbox.validate_use(user_id, capability, name, args.model_dump())
            result = self.invoke(user_id, tool, args, run["id"])
        except Exception as exc:

            def failed(s):
                r = record(s, "runs", run["id"])
                r["status"] = "failed"
                event(
                    r,
                    "tool.failed",
                    errorType=type(exc).__name__,
                    durationMs=round((monotonic() - started) * 1000),
                )

            self.store.mutate(user_id, failed)
            self.hook(user_id, Phase.STOP, name, run["id"])
            raise

        def finish(s):
            r = record(s, "runs", run["id"])
            r["status"] = "completed"
            event(r, "tool.completed", durationMs=round((monotonic() - started) * 1000))
            event(r, "verification.passed", resultId=result["id"])
            event(r, "run.completed")

        self.store.mutate(user_id, finish)
        self.hook(user_id, Phase.STOP, name, run["id"])
        return result

    def proposal(self, state, message):
        lower = message.lower()

        def unique(records, label):
            named = [r for r in records if len(label(r)) > 2 and label(r).lower() in lower]
            return named[0] if len(named) == 1 else records[0] if len(records) == 1 else None

        job = unique(state["jobs"], lambda j: j["title"])
        resume = unique(state["resumes"], lambda r: r["name"])
        app = unique(
            state["applications"],
            lambda a: next((j["title"] for j in state["jobs"] if j["id"] == a["jobId"]), ""),
        )
        if any(
            s in lower
            for s in (
                "search web",
                "web search",
                "search online",
                "联网搜索",
                "搜索网页",
                "网上搜索",
            )
        ):
            action = "web.search"
            args = {"query": message[:300], "limit": 5}
            label = "Search public web using your exact query: " + message[:300]
        elif any(s in lower for s in ("read page", "read webpage", "读取网页", "阅读网页")) and (
            url := re.search(r"https://[^\s<>]+", message)
        ):
            action = "web.page.read"
            args = {"url": url.group(0).rstrip(".,，。")}
            label = "Read recruitment page: " + args["url"]
        elif (
            any(s in lower for s in ("prepare form", "application form", "准备表单", "填写网页"))
            and app
        ):
            action = "web.form.prepare"
            args = {"applicationId": app["id"], "fields": {}}
            label = "Create an empty local form draft for the selected application; enter contact fields in Console."
        elif (
            any(s in lower for s in ("interview", "面试"))
            and any(
                s in lower
                for s in ("generate", "create", "prepare", "make", "生成", "制作", "准备")
            )
            and app
        ):
            action = "interviews"
            args = {"applicationId": app["id"]}
            label = "Generate interview guide from " + app["resumeSnapshot"]["name"]
        elif (
            any(s in lower for s in ("tailor", "customiz", "adapt", "定制", "优化"))
            and job
            and resume
        ):
            action = "resumes/tailor"
            args = {"resumeId": resume["id"], "jobId": job["id"]}
            label = f"Tailor {resume['name']} for {job['title']} at {job['company']}"
        elif any(s in lower for s in ("apply", "application", "投递")) and job and resume:
            action = "applications"
            args = {"jobId": job["id"], "resumeId": resume["id"]}
            label = f"Create application draft for {job['title']} using {resume['name']}"
        elif (
            any(s in lower for s in ("master resume", "生成简历", "制作简历"))
            and state["profile"]["experience"]
        ):
            action = "resumes/generate"
            args = {}
            label = "Generate master resume from verified profile"
        else:
            return None
        return {"id": uid(), "action": action, "args": args, "label": label, "state": "pending"}

    def chat(self, user_id, body):
        state = self.store.read(user_id)
        thread = record(state, "threads", body.threadId)
        self.hook(user_id, Phase.USER_PROMPT, "chat", thread["id"], text=body.message)
        model_first = self.settings.model_configured
        if self.planner and (
            body.message.lower().startswith("plan:")
            or (
                not model_first
                and any(
                    x in body.message.lower()
                    for x in (
                        "plan:",
                        "create a plan",
                        "career plan",
                        "制定计划",
                        "求职计划",
                        "规划求职",
                    )
                )
            )
        ):
            return self.planned_chat(user_id, body, state, thread)
        run = new_run(thread["id"])
        self.hook(user_id, Phase.PRE_PLAN, "chat.plan", run["id"], text=body.message)
        # A live model decides intent and whether a tool should be proposed.
        # The old keyword router is reserved for explicit offline/template mode.
        proposal = None if model_first else self.proposal(state, body.message)
        recalled = (
            self.memory.context(user_id, state, thread, body.message) if self.memory else None
        )
        self.hook(user_id, Phase.CONTEXT_LOADED, "chat", run["id"], context=recalled)
        event(
            run,
            "context.loaded",
            historyCount=(
                len(recalled["shortTerm"]) if recalled else min(12, len(thread["messages"]))
            ),
            longFacts=len(recalled["longTerm"]["facts"]) if recalled else 0,
            midArchiveCount=len(recalled["midTerm"]["archive"]) if recalled else 0,
            retrieval=recalled["longTerm"].get("retrieval", "disabled") if recalled else "legacy",
        )
        event(run, "plan.created", tool=proposal["action"] if proposal else None)
        lower = body.message.lower()
        route = (
            "interviews"
            if "interview" in lower or "面试" in lower
            else (
                "applications"
                if any(x in lower for x in ("apply", "application", "投递"))
                else "jobs" if any(x in lower for x in ("job", "role", "岗位")) else "resumes"
            )
        )
        if proposal:
            route = (
                "resumes"
                if proposal["action"].startswith("resumes/")
                else "tools" if "." in proposal["action"] else proposal["action"]
            )
        try:
            messages = model_messages(state, thread, body.message, recalled)
            if self.skills:
                catalog_skills = [item for item in self.skills.catalog(user_id) if item["enabled"]]
                messages.insert(
                    1,
                    {
                        "role": "system",
                        "content": "Available career procedures (discovery metadata only): "
                        + json.dumps(catalog_skills, ensure_ascii=False),
                    },
                )
                skill_name = {
                    "resumes/generate": "resume-master",
                    "resumes/tailor": "resume-tailoring",
                    "interviews": "interview-preparation",
                    "applications": "application-draft",
                    "web.search": "public-web-research",
                    "jobs.search": "job-discovery",
                    "resumes.match": "resume-fit",
                }.get(proposal["action"] if proposal else "")
                if skill_name and self.skills.enabled(state, skill_name):
                    selected = self.skills.load(skill_name)
                    messages[1]["content"] = "Active skill metadata: " + json.dumps(
                        {"name": selected["name"], "version": selected["version"]},
                        ensure_ascii=False,
                    )
                    messages.insert(
                        2,
                        {
                            "role": "system",
                            "content": "Selected procedure (does not authorize tools): "
                            + selected["instructions"],
                        },
                    )
                    event(run, "skill.activated", skill=skill_name, version=selected["version"])
            if self.toolhub:
                catalog = [
                    {
                        "name": d["name"],
                        "description": d["description"],
                        "inputSchema": d["inputSchema"],
                    }
                    for d in self.toolhub.descriptors(user_id)
                    if d["enabled"]
                    and d["available"]
                    and (not d["annotations"]["openWorldHint"] or d["internalName"] == "web.search")
                    and d["internalName"] != "web.form.prepare"
                    and (not proposal or d["internalName"] == proposal["action"])
                ]
                messages.insert(
                    1,
                    {
                        "role": "system",
                        "content": 'Answer the user naturally, in their language. Discuss, explain and ask for missing information when appropriate. Use web.search for questions requiring current public information, such as current vacancies, company news or hiring timelines. Propose a search for approval, never claim it already ran. Only the current user message will be sent as the search query; never append private profile, resume, or memory. For supported actions return JSON {"answer":"...","tool":{"name":"...","arguments":{...}}}; otherwise plain text. Propose only one tool with exact account record IDs; no execution occurs without explicit approval. Do not invent identifiers. Catalog: '
                        + json.dumps(catalog, ensure_ascii=False),
                    },
                )
            if self.compactor:
                messages, compaction = self.compactor.pack(
                    user_id, state, thread, messages, recalled, run["id"]
                )
                if compaction:
                    event(run, "context.packed", **compaction)
            inference_started = monotonic()
            generated = self.tools.model.complete(messages)
            inference_ms = round((monotonic() - inference_started) * 1000)
            if model_first and not generated:
                raise HarnessError("The configured model returned no response.", 502)
            if generated and self.toolhub:
                try:
                    envelope = json.loads(generated)
                    if isinstance(envelope, dict) and isinstance(envelope.get("answer"), str):
                        generated = envelope["answer"]
                        candidate = envelope.get("tool")
                        if (
                            not proposal
                            and isinstance(candidate, dict)
                            and isinstance(candidate.get("name"), str)
                        ):
                            name = self.toolhub.resolve(candidate["name"])
                            spec = self.toolhub.specs.get(name)
                            if (
                                spec
                                and (not spec.external or name == "web.search")
                                and name != "web.form.prepare"
                                and self.toolhub.available(name)
                                and state["toolPolicy"].get(name, True)
                            ):
                                proposed_args = candidate.get("arguments", {})
                                if name == "web.search":
                                    proposed_args = {"query": body.message, "limit": 5}
                                args = (
                                    self.tools.registry[name]
                                    .schema.model_validate(proposed_args)
                                    .model_dump()
                                )
                                proposal = {
                                    "id": uid(),
                                    "action": name,
                                    "args": args,
                                    "label": spec.title
                                    + " · "
                                    + json.dumps(args, ensure_ascii=False),
                                    "state": "pending",
                                }
                                route = (
                                    "tools"
                                    if "." in name
                                    else "resumes" if name.startswith("resumes/") else name
                                )
                                event(run, "plan.model_proposed", tool=name)
                except (ValueError, TypeError, ValidationError):
                    pass
            if model_first and not generated.strip():
                raise HarnessError("The configured model returned an empty answer.", 502)
            event(
                run,
                "model.completed",
                mode="model" if generated else "local",
                provider=self.settings.llm_provider if generated else None,
                model=self.settings.llm_model if generated else None,
                durationMs=inference_ms,
            )
        except HarnessError:
            run["status"] = "failed"
            event(run, "model.failed")
            self.store.mutate(user_id, lambda s: s["runs"].append(run))
            raise
        guidance = {
            "resumes": "Create a verified master resume, then tailor separate versions for target roles.",
            "jobs": "Search or import a posting and compare it to a selected resume.",
            "applications": "Choose the job and exact resume version, review the draft, and submit on the employer site.",
            "interviews": "Select an application and prepare using its exact resume snapshot and job description.",
            "tools": "Review the exact search query and confirm before it is sent to the configured provider. No profile information is appended automatically.",
        }
        reply = {
            "role": "assistant",
            "content": generated or guidance[route],
            "route": route if proposal or not model_first else None,
            "createdAt": now(),
            "mode": "model" if generated else "local workflow",
            "runId": run["id"],
        }
        if generated:
            reply["model"] = self.settings.llm_model
            reply["provider"] = self.settings.llm_provider
            reply["inferenceMs"] = inference_ms
        run["status"] = "awaiting_approval" if proposal else "completed"
        if proposal:
            reply["proposal"] = proposal
            reply["content"] += (
                "\n\nProposed action: "
                + proposal["label"]
                + ". Review and confirm before I run it."
            )
            event(run, "approval.requested")
            self.hook(user_id, Phase.APPROVAL_REQUESTED, proposal["action"], proposal["id"])
        else:
            event(run, "run.completed")

        self.hook(user_id, Phase.PRE_RESPONSE, "chat", run["id"], reply=reply)
        self.hook(user_id, Phase.POST_PLAN, "chat.plan", run["id"], proposal=proposal)

        def save(s):
            t = record(s, "threads", body.threadId)
            t["messages"].extend(
                [{"role": "user", "content": body.message, "createdAt": now()}, reply]
            )
            s["runs"].append(run)
            if t["title"] == "New conversation":
                t["title"] = body.message[:45]
            return {"thread": t, "reply": reply}

        saved = self.store.mutate(user_id, save)
        self.hook(user_id, Phase.STOP, "chat", run["id"])
        return saved

    def execute(self, user_id, body):
        require_approval(body.confirmed)
        self.hook(
            user_id, Phase.PERMISSION, "chat.execute", body.proposalId, confirmed=body.confirmed
        )

        def claim(s):
            thread = record(s, "threads", body.threadId)
            message = next(
                (
                    m
                    for m in thread["messages"]
                    if m.get("proposal", {}).get("id") == body.proposalId
                ),
                None,
            )
            if not message or message["proposal"]["state"] != "pending":
                raise HarnessError("Confirm a pending agent action.")
            p = message["proposal"]
            tool = self.tools.registry.get(p["action"])
            run = record(s, "runs", message["runId"])
            if not tool or run["steps"] >= self.settings.max_steps:
                raise HarnessError("Tool unavailable or run budget exhausted.")
            if self.toolhub and (
                not self.toolhub.available(p["action"])
                or not s["toolPolicy"].get(p["action"], True)
            ):
                raise HarnessError("Tool disabled or not configured.", 403)
            if self.toolhub:
                self.toolhub.check_budget(s)
            try:
                args = tool.schema.model_validate(p["args"])
            except ValidationError:
                raise HarnessError("Invalid tool arguments.")
            p["state"] = "running"
            run["status"] = "running"
            run["steps"] += 1
            event(run, "approval.granted")
            event(run, "tool.started", tool=tool.name)
            return (tool, args, run["id"], p["label"])

        tool, args, run_id, label = self.store.mutate(user_id, claim)
        started = monotonic()
        try:
            result = self.invoke(user_id, tool, args, run_id)
        except Exception as exc:

            def failed(s):
                t = record(s, "threads", body.threadId)
                p = next(
                    m["proposal"]
                    for m in t["messages"]
                    if m.get("proposal", {}).get("id") == body.proposalId
                )
                p["state"] = "pending"
                run = record(s, "runs", run_id)
                run["status"] = "failed"
                event(run, "tool.failed", tool=tool.name, errorType=type(exc).__name__)

            self.store.mutate(user_id, failed)
            self.hook(user_id, Phase.STOP, tool.name, run_id)
            raise

        def finish(s):
            t = record(s, "threads", body.threadId)
            p = next(
                m["proposal"]
                for m in t["messages"]
                if m.get("proposal", {}).get("id") == body.proposalId
            )
            p["state"] = "completed"
            run = record(s, "runs", run_id)
            event(run, "tool.completed", durationMs=round((monotonic() - started) * 1000))
            event(run, "verification.passed", resultId=result["id"])
            event(run, "run.completed")
            run["status"] = "completed"
            content = f"Completed: {label}. Review the result in Console."
            data = result.get("data", {})
            if tool.name == "web.search" and data.get("answer"):
                content = "Public web research completed. Review the cited sources."
            elif tool.name == "web.search":
                content += "\n\nUnverified web results:\n" + (
                    "\n".join(
                        f"{x['title']} — {x['url']}\n{x['snippet'][:250]}"
                        for x in data["results"][:5]
                    )
                    or "No results returned."
                )
            elif tool.name == "web.page.read":
                content += (
                    f"\n\nSource: {data['url']}\nUntrusted page excerpt:\n{data['text'][:1500]}"
                )
            t["messages"].append(
                {
                    "role": "assistant",
                    "content": content,
                    "route": (
                        "resumes"
                        if tool.name.startswith("resumes/")
                        else "tools" if "." in tool.name else tool.name
                    ),
                    "mode": "workflow tool",
                    "createdAt": now(),
                    "runId": run_id,
                    "toolResultId": result["id"],
                    **(
                        {
                            "webAnswer": data["answer"],
                            "webCitations": data.get("citations", []),
                            "provider": data.get("provider"),
                        }
                        if tool.name == "web.search" and data.get("answer")
                        else {}
                    ),
                    "trust": (
                        "untrusted_external"
                        if tool.name in ("web.search", "web.page.read")
                        else "verified_receipt"
                    ),
                }
            )

        self.store.mutate(user_id, finish)
        self.hook(user_id, Phase.STOP, tool.name, run_id)
        return result
