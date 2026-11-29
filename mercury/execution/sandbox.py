"""Trusted capability broker and isolated fixed-function worker.

This is an application capability boundary, not an OS-level arbitrary-code sandbox.
"""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from mercury.execution.runtime import HarnessError, digest, now, uid
from mercury.governance.policy import record, require_approval


LOCAL_READ = {"resumes.match", "jobs.search"}
LOCAL_DRAFT = {"resumes/generate", "resumes/tailor", "applications", "interviews"}
MODEL_TOOLS = {"resumes/generate", "resumes/tailor", "interviews"}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def graph_hash(plan):
    return digest(
        canonical(
            [
                {
                    **{k: s[k] for k in ("id", "tool", "arguments", "dependsOn")},
                    "skill": s.get("skill"),
                }
                for s in plan["steps"]
            ]
        )
    )


class CapabilityBroker:
    """Server-issued, account/plan-scoped, single-use-per-step capabilities."""

    def __init__(self, store, hub):
        self.store = store
        self.hub = hub

    def eligible(self, tool):
        spec = self.hub.specs.get(tool)
        if not spec or not self.hub.available(tool) or spec.external:
            return False
        if tool in MODEL_TOOLS and self.hub.settings.model_configured:
            return False
        return tool in LOCAL_READ | LOCAL_DRAFT

    def profile(self, tool):
        spec = self.hub.specs[tool]
        if tool == "resumes.match":
            runtime = "isolated-fixed-worker"
        elif tool == "web.form.fill":
            runtime = "isolated-browser-preview"
        elif spec.external or (tool in MODEL_TOOLS and self.hub.settings.model_configured):
            runtime = "configured-provider"
        elif tool == "memory.recall":
            runtime = "local-memory-adapter"
        else:
            runtime = "trusted-application-service"
        return {
            "runtime": runtime,
            "grantEligible": self.eligible(tool),
            "externalProvider": runtime in ("configured-provider", "isolated-browser-preview"),
            "arbitraryCode": False,
            "filesystemScope": "fixed service or worker paths",
        }

    def preview(self, state, plan):
        return [
            {
                "stepId": s["id"],
                "tool": s["tool"],
                "label": s["label"],
                "arguments": s["arguments"],
                "effect": "local read" if s["tool"] in LOCAL_READ else "local artifact creation",
            }
            for s in plan["steps"]
            if s["status"] == "pending"
            and s.get("attempts", 0) == 0
            and self.eligible(s["tool"])
            and state["skillPolicy"].get((s.get("skill") or {}).get("name"), True)
            and state["toolPolicy"].get(s["tool"], True)
        ]

    def grant(self, user_id, body):
        require_approval(body.confirmed)

        def issue(state):
            plan = record(state, "plans", body.planId)
            if plan["revision"] != body.revision or plan["status"] != "awaiting_approval":
                raise HarnessError("Plan changed; review it again.", 409)
            eligible = {s["stepId"]: s for s in self.preview(state, plan)}
            selected = list(dict.fromkeys(body.stepIds))
            if not selected or not set(selected) <= set(eligible):
                raise HarnessError("Requested scope contains an ineligible step.", 403)
            for old in state["executionGrants"]:
                if old["planId"] == plan["id"] and old["status"] == "active":
                    old["status"] = "revoked"
            grant = {
                "id": uid(),
                "planId": plan["id"],
                "epoch": plan.get("grantEpoch", 0),
                "graphHash": graph_hash(plan),
                "profileHash": digest(canonical(state["profile"])),
                "scope": [eligible[key] for key in selected],
                "used": {},
                "status": "active",
                "issuedAt": now(),
                "expiresAt": (
                    datetime.now(timezone.utc) + timedelta(minutes=body.minutes)
                ).isoformat(),
            }
            state["executionGrants"].append(grant)
            return grant

        return self.store.mutate(user_id, issue)

    def check(self, state, plan, grant_id, step=None):
        grant = record(state, "executionGrants", grant_id)
        if grant["planId"] != plan["id"] or grant["status"] != "active":
            raise HarnessError("Grant revoked or outside its plan scope.", 403)
        if datetime.fromisoformat(grant["expiresAt"]) <= datetime.now(timezone.utc):
            raise HarnessError("Execution grant expired.", 403)
        if grant["epoch"] != plan.get("grantEpoch", 0) or grant["graphHash"] != graph_hash(plan):
            raise HarnessError("Plan changed; a new grant is required.", 409)
        if grant["profileHash"] != digest(canonical(state["profile"])):
            raise HarnessError("Profile changed; review a new grant.", 409)
        if step is not None:
            scope = next((s for s in grant["scope"] if s["stepId"] == step["id"]), None)
            if not scope or scope["tool"] != step["tool"] or step["id"] in grant["used"]:
                raise HarnessError("Step is not covered by this grant.", 403)
            if (
                step.get("attempts", 0) != 0
                or not self.eligible(step["tool"])
                or not state["toolPolicy"].get(step["tool"], True)
            ):
                raise HarnessError("Step requires fresh approval.", 403)
        return grant

    def consume(self, state, plan, step, grant_id, args):
        grant = self.check(state, plan, grant_id, step)
        grant["used"][step["id"]] = {
            "at": now(),
            "argumentsHash": digest(canonical(args)),
            "tool": step["tool"],
        }
        return {"grantId": grant_id, "planId": plan["id"], "stepId": step["id"]}

    def validate_use(self, user_id, proof, tool, args):
        state = self.store.read(user_id)
        plan = record(state, "plans", proof["planId"])
        grant = self.check(state, plan, proof["grantId"])
        step = record({"steps": plan["steps"]}, "steps", proof["stepId"])
        used = grant["used"].get(step["id"])
        if (
            not used
            or step["status"] != "running"
            or plan["status"] != "running"
            or used["tool"] != tool
            or used["argumentsHash"] != digest(canonical(args))
        ):
            raise HarnessError("Invalid execution capability.", 403)
        if not self.eligible(tool) or not state["toolPolicy"].get(tool, True):
            raise HarnessError("Capability no longer permits this tool.", 403)

    def revoke(self, user_id, grant_id):
        def stop(state):
            grant = record(state, "executionGrants", grant_id)
            grant["status"] = "revoked"
            return grant

        return self.store.mutate(user_id, stop)


def isolated_match(resume_text, job_text):
    """Run a fixed deterministic function in a fresh process without app credentials."""
    payload = canonical({"resume": resume_text, "job": job_text}).encode("utf-8")
    if len(payload) > 240000:
        raise HarnessError("Worker input exceeds sandbox budget.", 413)
    worker = Path(__file__).with_name("worker.py").resolve()
    with TemporaryDirectory(prefix="mercury-worker-") as work:
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "SYSTEMROOT") if k in os.environ}
        env.update({"TEMP": work, "TMP": work, "TMPDIR": work})
        try:
            completed = subprocess.run(
                [sys.executable, "-I", "-S", str(worker)],
                input=payload,
                capture_output=True,
                cwd=work,
                env=env,
                timeout=5,
                check=True,
            )
            if len(completed.stdout) > 120000:
                raise ValueError("Worker output is too large")
            result = json.loads(completed.stdout)
            if (
                not isinstance(result, dict)
                or type(result.get("score")) is not int
                or not 0 <= result["score"] <= 100
                or not isinstance(result.get("matched"), list)
            ):
                raise ValueError("Invalid worker result")
            return result
        except subprocess.TimeoutExpired as exc:
            raise HarnessError("Isolated worker timed out.", 504) from exc
        except (OSError, subprocess.CalledProcessError, ValueError) as exc:
            raise HarnessError("Isolated worker failed.", 502) from exc
