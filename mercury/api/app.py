"""FastAPI API adapter; domain tools and harness are independent of HTTP."""

from threading import Lock
from time import monotonic
from fastapi import FastAPI, Depends, Request, Response, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from mercury.execution.config import ROOT, Settings
from mercury.execution.runtime import Store, HarnessError, uid, now
from mercury.governance.policy import verify_origin
from mercury.tooling.career import CareerTools
from mercury.lifecycle.runner import Harness
from mercury.lifecycle.workflow import CareerWorkflow
from mercury.lifecycle.planner import ReWOOPlanner
from mercury.context.memory import MemoryService
from mercury.tooling.registry import ToolHub
from mercury import contracts as S
from mercury.governance.hooks import Hook, HookEngine, Phase
from mercury.governance.rules import install_rules
from mercury.execution.sandbox import CapabilityBroker
from mercury.skills.registry import SkillRegistry
from mercury.context.compaction import ContextCompactor

COOKIE = "mercury_session"
FRONTEND = ROOT / "frontend"
STATIC = {
    "index.html",
    "mercury.css",
    "product-hero.css",
    "cinema.js",
    "platform.css",
    "platform.js",
    "assets/terrain-data.js",
    "assets/mercury-cockpit-frame.png",
    "assets/mercury-orbit.png",
    "assets/explorer.svg",
    "assets/mercury-pixel.ttf",
    "assets/mercury-cockpit.png",
}


def create_app(settings=None):
    settings = settings or Settings.from_env()
    store = Store(settings.database)
    tools = CareerTools(store, settings)
    memory = MemoryService(store, settings)
    harness = Harness(store, tools, settings, memory)
    workflow = CareerWorkflow(store, harness)
    hub = ToolHub(store, settings, tools, memory)
    harness.toolhub = hub
    skills = SkillRegistry(store, hub)
    harness.skills = skills
    tools.skills = skills
    sandbox = CapabilityBroker(store, hub)
    harness.sandbox = sandbox
    hub.sandbox = sandbox
    hooks = HookEngine(store)
    install_rules(hooks, hub)
    hooks.register(
        Hook(
            "reflection.consolidate",
            Phase.REFLECTION,
            lambda ctx: memory.reflection.learn(ctx.user_id, ctx.correlation_id),
            "Consolidate verified read outcomes as procedural memory.",
            gate=False,
            matcher="plan.*",
        )
    )
    harness.hooks = hooks
    compactor = ContextCompactor(store, settings, hooks)
    harness.compactor = compactor
    memory.hooks = hooks
    hub.hooks = hooks
    planner = ReWOOPlanner(store, harness)
    harness.planner = planner
    app = FastAPI(title="Mercury Career Harness", version="0.13.0")
    app.state.store = store
    app.state.harness = harness
    app.state.toolhub = hub
    app.state.planner = planner
    app.state.hooks = hooks
    app.state.sandbox = sandbox
    app.state.skills = skills
    app.state.compactor = compactor
    attempts = {}
    rate_lock = Lock()

    @app.exception_handler(HarnessError)
    async def domain_error(request, error):
        return JSONResponse({"error": str(error)}, status_code=error.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        return JSONResponse(
            {
                "error": "Invalid input: "
                + ", ".join(str(x["loc"][-1]) + " " + x["msg"] for x in error.errors())
            },
            status_code=422,
        )

    @app.middleware("http")
    async def safeguards(request, call_next):
        try:
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                verify_origin(request.headers.get("origin"), request.headers.get("host", ""))
            length = request.headers.get("content-length", "0")
            if not length.isdigit() or int(length) > 250000:
                return JSONResponse({"error": "Request too large."}, 413)
        except HarnessError as error:
            return JSONResponse({"error": str(error)}, error.status)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def user(request: Request):
        u = store.user(request.cookies.get(COOKIE))
        if not u:
            raise HarnessError("Please sign in.", 401)
        return u["id"]

    def rate(request):
        key = request.client.host if request.client else "local"
        t = monotonic()
        with rate_lock:
            count, until = attempts.get(key, (0, 0))
            count = count + 1 if until > t else 1
            until = until if until > t else t + 60
            attempts[key] = (count, until)
            if count > 15:
                raise HarnessError("Try again in one minute.", 429)

    def sign_in(response, u):
        response.set_cookie(
            COOKIE,
            store.session(u["id"]),
            max_age=604800,
            httponly=True,
            samesite="strict",
            secure=settings.secure_cookie,
            path="/",
        )
        hooks.emit(u["id"], Phase.SESSION_START, "sign_in")
        return {"user": u}

    @app.get("/api/health")
    def health():
        return {
            "ok": True,
            "backend": "FastAPI",
            "version": "0.13.0",
            "harness": "ETCLOVG",
            "memoryBackend": settings.memory_backend,
            "database": "SQLite",
            "modelProvider": settings.llm_provider,
            "modelConfigured": settings.model_configured,
            "model": settings.llm_model if settings.model_configured else None,
            "webSearchProvider": settings.web_search_provider,
            "webSearchConfigured": settings.web_search_configured,
        }

    @app.get("/api/session")
    def session(request: Request):
        return {
            "user": store.user(request.cookies.get(COOKIE)),
            "modelConfigured": settings.model_configured,
            "jobSearchConfigured": bool(settings.job_url),
            "webSearchProvider": settings.web_search_provider,
            "webSearchConfigured": settings.web_search_configured,
            "modelProvider": settings.llm_provider,
            "modelName": settings.llm_model if settings.model_configured else None,
        }

    @app.post("/api/register")
    def register(b: S.Login, request: Request, response: Response):
        rate(request)
        if not b.name:
            raise HarnessError("Name is required.")
        return sign_in(response, store.register(b.email.lower(), b.name, b.password))

    @app.post("/api/login")
    def login(b: S.Login, request: Request, response: Response):
        rate(request)
        return sign_in(response, store.login(b.email.lower(), b.password))

    @app.post("/api/logout")
    def logout(request: Request, response: Response, u=Depends(user)):
        store.logout(request.cookies.get(COOKIE))
        store.mutate(
            u,
            lambda s: [
                g.update(status="revoked") for g in s["executionGrants"] if g["status"] == "active"
            ],
        )
        hooks.emit(u, Phase.SESSION_END, "sign_out")
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/workspace")
    def workspace(u=Depends(user)):
        return store.read(u)

    @app.get("/api/runs")
    def runs(u=Depends(user)):
        return {"runs": store.read(u)["runs"][-100:]}

    @app.get("/api/governance/hooks")
    def hook_inventory(u=Depends(user)):
        return hooks.inventory(u)

    @app.get("/api/tools")
    @app.get("/api/tools/list")
    def registry(u=Depends(user)):
        return {"tools": hub.descriptors(u)}

    @app.get("/api/skills")
    def skill_catalog(u=Depends(user)):
        return {"skills": skills.catalog(u)}

    @app.get("/api/skills/{name}")
    def skill_detail(name: str, u=Depends(user)):
        skill = skills.load(name)
        return {
            **skill,
            "recipe": skill["recipe"].model_dump(),
            "enabled": skills.enabled(store.read(u), name),
        }

    @app.get("/api/skills/{name}/resource")
    def skill_resource(name: str, path: str = Query(..., max_length=120), u=Depends(user)):
        return {"content": skills.resource(name, path)}

    @app.post("/api/skills/policy")
    def skill_policy(b: S.SkillPolicy, u=Depends(user)):
        result = skills.policy(u, b.name, b.enabled)
        hooks.emit(u, Phase.SKILL_POLICY_CHANGED, b.name)
        return result

    @app.post("/api/tools/prepare")
    def prepare_tool(b: S.ToolPrepare, u=Depends(user)):
        return hub.prepare(u, b)

    @app.post("/api/tools/call")
    def call_tool(b: S.ToolCall, u=Depends(user)):
        return hub.call(u, b, harness)

    @app.post("/api/tools/policy")
    def tool_policy(b: S.ToolPolicy, u=Depends(user)):
        return hub.policy(u, b)

    @app.post("/api/profile")
    def profile(b: S.Profile, u=Depends(user)):
        p = b.model_dump()
        result = store.mutate(u, lambda s: (s.update(profile=p), p)[1])
        memory.sync_profile(u)
        return result

    @app.get("/api/memory")
    def memory_inventory(u=Depends(user)):
        return memory.inventory(u)

    @app.get("/api/context/checkpoints")
    def context_checkpoints(u=Depends(user)):
        return compactor.inventory(u)

    @app.get("/api/context/evidence/{result_id}")
    def context_evidence(result_id: str, u=Depends(user)):
        return compactor.evidence(u, result_id)

    @app.get("/api/context/checkpoints/{snapshot_id}/history/{index}")
    def context_history(snapshot_id: str, index: int, u=Depends(user)):
        return compactor.history_source(u, snapshot_id, index)

    @app.post("/api/memory/settings")
    def memory_settings(b: S.MemorySettings, u=Depends(user)):
        return memory.set_settings(u, {**memory.settings(u), **b.model_dump(exclude_unset=True)})

    @app.post("/api/memory/notes")
    def memory_note(b: S.MemoryNote, u=Depends(user)):
        hooks.emit(u, Phase.MEMORY_WRITE, "note", confirmed=b.confirmed)
        return memory.add_note(u, b.label, b.text)

    @app.post("/api/memory/revise")
    def memory_revision(b: S.MemoryRevision, u=Depends(user)):
        hooks.emit(u, Phase.MEMORY_WRITE, "revise", confirmed=b.confirmed)
        return memory.revise_note(u, b.sourceId, b.text)

    @app.post("/api/memory/forget")
    def memory_forget(b: S.MemoryForget, u=Depends(user)):
        hooks.emit(u, Phase.MEMORY_WRITE, "forget", confirmed=b.confirmed)
        return memory.forget_note(u, b.sourceId)

    @app.get("/api/memory/source/{source_id}")
    def memory_source(source_id: str, u=Depends(user)):
        return memory.source(u, source_id)

    @app.get("/api/memory/recall")
    def memory_recall(q: str = Query("", max_length=8000), u=Depends(user)):
        cfg = memory.settings(u)
        return (
            memory.long_context(u, q, cfg["longBudget"])
            if cfg["longEnabled"]
            else {"facts": [], "disabled": True}
        )

    @app.get("/api/memory/lessons")
    def reflection_lessons(objective: str = Query("", max_length=100), u=Depends(user)):
        return memory.reflection.recall(u, objective)

    @app.post("/api/memory/lessons/forget")
    def forget_reflection(b: S.MemoryForget, u=Depends(user)):
        hooks.emit(u, Phase.MEMORY_WRITE, "forget", confirmed=b.confirmed)
        return memory.reflection.forget(u, b.sourceId)

    @app.post("/api/resumes")
    def resume(b: S.Resume, u=Depends(user)):
        return tools.create_resume(u, b)

    @app.post("/api/resumes/generate")
    def master(b: S.Generate, u=Depends(user)):
        return harness.direct(u, "resumes/generate", b)

    @app.post("/api/resumes/revise")
    def revise(b: S.Revise, u=Depends(user)):
        return tools.revise(u, b)

    @app.post("/api/resumes/tailor")
    def tailor(b: S.Tailor, u=Depends(user)):
        return harness.direct(u, "resumes/tailor", b)

    @app.post("/api/jobs")
    def save_job(b: S.Job, u=Depends(user)):
        return tools.save_job(u, b)

    @app.get("/api/jobs/search")
    def search(
        q: str = Query("", max_length=200),
        location: str = Query("", max_length=200),
        resumeId: str = Query("", max_length=100),
        u=Depends(user),
    ):
        return harness.direct(
            u, "jobs.search", S.JobSearch(q=q, location=location, resumeId=resumeId)
        )["data"]

    @app.post("/api/applications")
    def application(b: S.Application, u=Depends(user)):
        return harness.direct(u, "applications", b)

    @app.post("/api/applications/status")
    def status(b: S.ApplicationStatus, u=Depends(user)):
        if b.status == "Submitted":
            hooks.emit(
                u,
                Phase.HUMAN_CHECKPOINT,
                "record_submission",
                b.applicationId,
                confirmed=b.confirmed,
                applicationId=b.applicationId,
            )
        return tools.status(u, b)

    @app.post("/api/interviews")
    def guide(b: S.Guide, u=Depends(user)):
        return harness.direct(u, "interviews", b)

    @app.post("/api/threads")
    def thread(u=Depends(user)):
        return tools.append(
            u,
            "threads",
            {"id": uid(), "title": "New conversation", "messages": [], "createdAt": now()},
        )

    @app.post("/api/chat")
    def chat(b: S.Chat, u=Depends(user)):
        return harness.chat(u, b)

    @app.post("/api/threads/delete")
    def delete_thread(b: S.ThreadDelete, u=Depends(user)):
        return store.delete_thread(u, b.threadId)

    @app.post("/api/agent/execute")
    def execute(b: S.Execute, u=Depends(user)):
        return harness.execute(u, b)

    @app.post("/api/workflows")
    def start_workflow(b: S.WorkflowStart, u=Depends(user)):
        return workflow.start(u, b)

    @app.post("/api/workflows/advance")
    def advance_workflow(b: S.WorkflowAdvance, u=Depends(user)):
        return workflow.advance(u, b)

    @app.post("/api/workflows/cancel")
    def cancel_workflow(b: S.WorkflowCancel, u=Depends(user)):
        return workflow.cancel(u, b)

    @app.get("/api/plans")
    def plans(u=Depends(user)):
        return {"plans": store.read(u)["plans"]}

    @app.post("/api/plans")
    def create_plan(b: S.PlanCreate, u=Depends(user)):
        return planner.create(u, b)

    @app.post("/api/plans/execute")
    def execute_plan(b: S.PlanStep, u=Depends(user)):
        return planner.execute(u, b)

    @app.get("/api/plans/{plan_id}/grant-preview")
    def grant_preview(plan_id: str, u=Depends(user)):
        from mercury.governance.policy import record

        state = store.read(u)
        plan = record(state, "plans", plan_id)
        return {
            "planId": plan_id,
            "revision": plan["revision"],
            "eligible": sandbox.preview(state, plan),
        }

    @app.post("/api/plans/grant")
    def issue_grant(b: S.PlanGrant, u=Depends(user)):
        hooks.emit(u, Phase.PERMISSION, "plan.grant", b.planId, confirmed=b.confirmed)
        grant = sandbox.grant(u, b)
        hooks.emit(u, Phase.CAPABILITY_GRANTED, "plan.grant", grant["id"])
        return grant

    @app.post("/api/plans/run-granted")
    def run_granted(b: S.GrantedRun, u=Depends(user)):
        return planner.run_granted(u, b)

    @app.post("/api/plans/revoke-grant")
    def revoke_grant(b: S.GrantRevoke, u=Depends(user)):
        hooks.emit(u, Phase.PERMISSION, "plan.revoke", b.grantId, confirmed=b.confirmed)
        grant = sandbox.revoke(u, b.grantId)
        hooks.emit(u, Phase.CAPABILITY_REVOKED, "plan.revoke", grant["id"])
        return grant

    @app.post("/api/plans/replan")
    def revise_plan(b: S.PlanChange, u=Depends(user)):
        return planner.replan(u, b)

    @app.post("/api/plans/cancel")
    def cancel_plan(b: S.PlanChange, u=Depends(user)):
        return planner.cancel(u, b)

    @app.get("/")
    def home():
        return FileResponse(FRONTEND / "index.html")

    @app.get("/{name:path}", include_in_schema=False)
    def static(name: str):
        if name not in STATIC:
            raise HarnessError("Not found.", 404)
        return FileResponse(FRONTEND / name)

    return app


app = create_app()
