"""Persistent sequential career plan with human checkpoints and bounded retries."""

from mercury.execution.runtime import HarnessError, uid, now
from mercury.governance.policy import record, require_approval
from mercury.observability.traces import event
from mercury import contracts as S
from mercury.governance.hooks import Phase

STEPS = (
    ("master", "Create or select master resume"),
    ("job", "Choose a saved opportunity"),
    ("tailor", "Tailor resume to opportunity"),
    ("draft", "Create application draft"),
    ("submission", "Confirm external submission"),
    ("guide", "Generate interview guide"),
)


class CareerWorkflow:
    def __init__(self, store, harness):
        self.store = store
        self.harness = harness

    def start(self, user_id, b):
        def begin(s):
            if b.resumeId:
                if record(s, "resumes", b.resumeId)["jobId"]:
                    raise HarnessError("Select a master resume, not a job-tailored version.")
            elif not s["profile"]["experience"]:
                raise HarnessError("Add verified experience or select a master resume first.")
            if b.jobId:
                record(s, "jobs", b.jobId)
            w = {
                "id": uid(),
                "name": b.name or "Career workflow",
                "createdAt": now(),
                "status": "awaiting_approval",
                "cursor": 0,
                "steps": [
                    {"key": key, "label": label, "status": "pending", "attempts": 0}
                    for key, label in STEPS
                ],
                "refs": {"masterId": b.resumeId, "jobId": b.jobId},
                "events": [],
            }
            event(w, "workflow.started")
            s["workflows"].append(w)
            return w

        return self.store.mutate(user_id, begin)

    def advance(self, user_id, b):
        require_approval(b.confirmed)
        self.harness.hook(
            user_id, Phase.PERMISSION, "workflow.advance", b.workflowId, confirmed=b.confirmed
        )

        def claim(s):
            w = record(s, "workflows", b.workflowId)
            if w["status"] not in ("awaiting_approval", "failed"):
                raise HarnessError("Workflow cannot advance in its current state.", 409)
            step = w["steps"][w["cursor"]]
            key = step["key"]
            refs = w["refs"]
            if b.expectedStep != key:
                raise HarnessError("Workflow step changed; refresh before approving.", 409)
            if step["attempts"] >= self.harness.settings.max_steps:
                raise HarnessError("Step retry budget exhausted.", 409)
            if key == "job":
                selected = b.jobId or refs.get("jobId")
                record(s, "jobs", selected)
                refs["jobId"] = selected
            if key == "submission":
                a = record(s, "applications", refs["applicationId"])
                if not a.get("submittedAt"):
                    raise HarnessError(
                        "Submit the exact resume on the employer site and confirm Submitted in Applications first.",
                        409,
                    )
            step["attempts"] += 1
            step["status"] = "running"
            w["status"] = "running"
            event(w, "step.started", step=key)
            return key, dict(refs)

        key, refs = self.store.mutate(user_id, claim)
        try:
            if key == "master":
                result = (
                    refs.get("masterId")
                    or self.harness.direct(user_id, "resumes/generate", S.Generate())["id"]
                )
                field = "masterId"
            elif key == "job":
                result = refs["jobId"]
                field = "jobId"
            elif key == "tailor":
                result = self.harness.direct(
                    user_id,
                    "resumes/tailor",
                    S.Tailor(resumeId=refs["masterId"], jobId=refs["jobId"]),
                )["id"]
                field = "tailoredId"
            elif key == "draft":
                result = self.harness.direct(
                    user_id,
                    "applications",
                    S.Application(resumeId=refs["tailoredId"], jobId=refs["jobId"]),
                )["id"]
                field = "applicationId"
            elif key == "submission":
                self.harness.hook(
                    user_id,
                    Phase.HUMAN_CHECKPOINT,
                    "workflow.submission",
                    b.workflowId,
                    confirmed=b.confirmed,
                    applicationId=refs["applicationId"],
                )
                result = refs["applicationId"]
                field = "submittedApplicationId"
            else:
                result = self.harness.direct(
                    user_id, "interviews", S.Guide(applicationId=refs["applicationId"])
                )["id"]
                field = "guideId"
        except Exception as exc:

            def failed(s):
                w = record(s, "workflows", b.workflowId)
                w["status"] = "failed"
                w["steps"][w["cursor"]]["status"] = "failed"
                event(w, "step.failed", step=key, errorType=type(exc).__name__)

            self.store.mutate(user_id, failed)
            raise

        def finish(s):
            w = record(s, "workflows", b.workflowId)
            w["refs"][field] = result
            step = w["steps"][w["cursor"]]
            step["status"] = "completed"
            step["resultId"] = result
            event(w, "step.completed", step=key, resultId=result)
            w["cursor"] += 1
            w["status"] = "completed" if w["cursor"] == len(w["steps"]) else "awaiting_approval"
            return w

        completed = self.store.mutate(user_id, finish)
        if completed["status"] == "completed":
            self.harness.hook(user_id, Phase.STOP, "workflow.completed", b.workflowId)
        return completed

    def cancel(self, user_id, b):
        def stop(s):
            w = record(s, "workflows", b.workflowId)
            if w["status"] not in ("awaiting_approval", "failed"):
                raise HarnessError("Only a paused or failed workflow can be cancelled.", 409)
            w["status"] = "cancelled"
            event(w, "workflow.cancelled")
            return w

        return self.store.mutate(user_id, stop)
