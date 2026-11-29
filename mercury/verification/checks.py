"""V — deterministic validation of provenance, matching and outputs."""

from mercury.execution.runtime import HarnessError
from mercury.execution.worker import keyword_match


def match(resume, job):
    return keyword_match(
        resume["content"] if resume else "", job["description"] + " " + job["title"]
    )


def checked_text(value, limit=30000):
    if not isinstance(value, str) or not value.strip():
        raise HarnessError("Empty generated output.", 502)
    return value.strip()[:limit]


def verify_snapshot(state, application):
    resume = next((r for r in state["resumes"] if r["id"] == application["resumeId"]), None)
    if not resume or application["resumeSnapshot"] != {
        "name": resume["name"],
        "content": resume["content"],
    }:
        raise HarnessError("Resume snapshot provenance check failed.", 409)


def verify_tool_result(state, tool, result, args):
    """Check stored result identity and lineage, not factual truth of model prose."""
    if result.get("tool") == tool:
        if not isinstance(result.get("data"), dict) or result not in state["toolResults"]:
            raise HarnessError("Tool receipt integrity check failed.", 409)
        if (
            tool in ("web.form.prepare", "web.form.fill")
            and result["data"].get("externalSubmitted") is not False
        ):
            raise HarnessError("Unexpected external submission state.", 409)
        return True
    collection = "resumes" if tool.startswith("resumes/") else tool
    stored = next((r for r in state[collection] if r["id"] == result.get("id")), None)
    if stored != result:
        raise HarnessError("Tool result was not committed correctly.", 409)
    if collection == "resumes":
        checked_text(result["content"])
        if tool.endswith("tailor") and (
            result["parentId"] != args.resumeId or result["jobId"] != args.jobId
        ):
            raise HarnessError("Tailored resume lineage mismatch.", 409)
    elif tool == "applications":
        verify_snapshot(state, result)
        if (
            result["resumeId"] != args.resumeId
            or result["jobId"] != args.jobId
            or result["status"] != "Draft"
        ):
            raise HarnessError("Application draft mismatch.", 409)
    elif tool == "interviews":
        a = next((x for x in state["applications"] if x["id"] == args.applicationId), None)
        if (
            not a
            or result["applicationId"] != a["id"]
            or result["resumeId"] != a["resumeId"]
            or result["jobId"] != a["jobId"]
        ):
            raise HarnessError("Interview guide lineage mismatch.", 409)
        checked_text(result["content"])
    return True
