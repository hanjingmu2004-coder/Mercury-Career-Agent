"""O — account-scoped run/event metadata, without resumes, prompts or tokens."""

from mercury.execution.runtime import now, uid


def event(run, kind, **fields):
    # Only metadata explicitly supplied by harness code goes into the trace.
    run["events"].append({"at": now(), "type": kind, **fields})


def new_run(thread_id, tool=None):
    run = {
        "id": uid(),
        "threadId": thread_id,
        "status": "planning",
        "tool": tool,
        "createdAt": now(),
        "events": [],
        "steps": 0,
    }
    event(run, "run.started")
    return run
