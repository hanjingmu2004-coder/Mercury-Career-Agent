"""Evidence-preserving context assembly and internal compaction meta-skill."""

import copy
import json
from pathlib import Path

from mercury.context.budget import TokenBudget
from mercury.context.memory import encoded
from mercury.execution.runtime import HarnessError, digest, now, uid
from mercury.governance.hooks import Phase
from mercury.context.window import history_content

SKILL = Path(__file__).with_name("skills") / "context-compaction"


class ContextCompactor:
    def __init__(self, store, settings, hooks=None, counter=None):
        self.store = store
        self.hooks = hooks
        self.budget = TokenBudget(settings, counter=counter)
        self.policy = json.loads((SKILL / "policy.json").read_text(encoding="utf-8"))
        if not 0 < self.policy["target"] < self.policy["trigger"] < 1:
            raise HarnessError("Invalid context compaction policy.", 503)
        with store.connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS context_snapshots (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                    thread_id TEXT NOT NULL, run_id TEXT NOT NULL, created_at TEXT NOT NULL,
                    stats TEXT NOT NULL, checkpoint TEXT NOT NULL, sha256 TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS context_snapshots_scope ON context_snapshots(user_id,created_at);
            """
            )

    @staticmethod
    def plan_checkpoint(plan, state):
        for evidence in plan["evidence"].values():
            tool = evidence["tool"]
            collection = (
                "resumes"
                if tool.startswith("resumes/")
                else (
                    "applications"
                    if tool in ("applications", "human.submission")
                    else "interviews" if tool == "interviews" else "toolResults"
                )
            )
            found = next((r for r in state[collection] if r["id"] == evidence["resultId"]), None)
            if not found or (collection == "toolResults" and found.get("tool") != tool):
                raise HarnessError("Plan evidence could not be verified before compaction.", 409)
        order = plan["search"]["order"]
        next_id = next((key for key in order if key not in plan["evidence"]), None)
        next_step = next((s for s in plan["steps"] if s["id"] == next_id), None)
        return {
            "id": plan["id"],
            "revision": plan["revision"],
            "objective": plan["objective"],
            "goal": plan["goal"],
            "status": plan["status"],
            "evidence": {
                key: {"resultId": value["resultId"], "tool": value["tool"]}
                for key, value in plan["evidence"].items()
            },
            "pendingSteps": [s["id"] for s in plan["steps"] if s["id"] not in plan["evidence"]],
            "nextStep": (
                {k: next_step[k] for k in ("id", "tool", "arguments", "dependsOn")}
                if next_step
                else None
            ),
            "skills": [
                {"name": s["name"], "version": s["version"], "digest": s["digest"]}
                for s in plan.get("skills", [])
            ],
        }

    def pack(self, user_id, state, thread, messages, recalled, run_id):
        """Only remove whole optional units. Required messages and exact evidence remain intact."""
        if recalled is None:
            self.budget.enforce(messages)
            return messages, None
        systems = [m for m in messages[:-1] if m["role"] == "system"]
        latest = messages[-1]
        if latest["role"] != "user":
            raise HarnessError("Missing current user message.", 409)
        cfg = recalled["settings"]
        original_mid = recalled["midTerm"]
        original_long = recalled["longTerm"]
        payload = {
            "midTerm": {k: [] for k in original_mid},
            "longTerm": {k: v for k, v in original_long.items() if k != "facts"},
            "contextNotice": "Some history or evidence may be omitted due to the context budget. Do not infer missing facts; inspect original records when needed.",
        }
        payload["longTerm"]["facts"] = []
        selected_history = []
        optional = []
        # Keep the plan referenced in this conversation, if any, as a complete structured unit.
        linked = next(
            (m.get("planId") for m in reversed(thread["messages"]) if m.get("planId")), None
        )
        active = [
            p for p in state.get("plans", []) if p["status"] not in ("completed", "cancelled")
        ]
        pinned = next((p for p in active if p["id"] == linked), None) if cfg["midEnabled"] else None
        plans = {p["id"]: p for p in active}
        if pinned:
            payload["midTerm"]["plans"].append(self.plan_checkpoint(pinned, state))
        for p in original_mid.get("plans", []):
            if p["id"] in plans and (not pinned or p["id"] != pinned["id"]):
                optional.append(("mid", "plans", self.plan_checkpoint(plans[p["id"]], state)))
        # Identity, target and location are already source-verified by long_context.
        for fact in original_long.get("facts", []):
            if fact["kind"] == "profile" and fact["label"] in ("name", "target", "location"):
                payload["longTerm"]["facts"].append(fact)
        # Recent turns are copied intact by MemoryService. Never squeeze out a suffix.
        recent_units = []
        for index in reversed(range(len(recalled["shortTerm"]))):
            m = recalled["shortTerm"][index]
            ref = recalled.get("shortRefs", [{}] * len(recalled["shortTerm"]))[index]
            source_index = ref.get("messageIndex", -1)
            if not 0 <= source_index < len(thread["messages"]):
                raise HarnessError("Conversation source reference missing.", 409)
            source = thread["messages"][source_index]
            if digest(encoded(source)) != ref["sha256"] or m != {
                "role": source["role"],
                "content": history_content(state, source),
            }:
                raise HarnessError("Conversation evidence failed integrity verification.", 409)
            recent_units.append(("history", "", {"message": m, "ref": ref}))
        fact_units = []
        for fact in original_long.get("facts", []):
            if fact not in payload["longTerm"]["facts"]:
                fact_units.append(("long", "facts", fact))
        # Interleave recent turns and relevant durable facts so one tier cannot consume
        # the entire remaining context before the other tier gets considered.
        for index in range(max(len(recent_units), len(fact_units))):
            if index < len(recent_units):
                optional.append(recent_units[index])
            if index < len(fact_units):
                optional.append(fact_units[index])
        for group in ("workflows", "applications", "resumes", "jobs", "archive"):
            optional.extend(("mid", group, item) for item in original_mid.get(group, []))

        def render():
            if "omittedChunks" in payload["longTerm"]:
                payload["longTerm"]["omittedChunks"] = max(
                    0, original_long["sourceChunks"] - len(payload["longTerm"]["facts"])
                )
            payload["historyWindow"] = {
                "sourceMessages": len(thread["messages"]),
                "includedMessages": len(selected_history),
            }
            return [
                *systems,
                {"role": "user", "content": encoded(payload)},
                *[entry["message"] for entry in reversed(selected_history)],
                latest,
            ]

        def target_list(kind, key):
            if kind == "history":
                return selected_history
            return payload["midTerm"][key] if kind == "mid" else payload["longTerm"][key]

        mandatory = self.budget.enforce(render())
        for kind, key, value in optional:
            target_list(kind, key).append(value)
        before = self.budget.count(render())
        for kind, key, value in reversed(optional):
            target_list(kind, key).pop()
        compacted = before > self.budget.limit * self.policy["trigger"]
        skill_pin = None
        target = (
            self.budget.limit
            if not compacted
            else max(mandatory, int(self.budget.limit * self.policy["target"]))
        )
        if compacted:
            # Internal meta-skill is activated only by the runtime, not by the model.
            text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
            skill_pin = {
                "name": "context-compaction",
                "version": "1.0.0",
                "digest": digest(text + encoded(self.policy)),
            }
            if self.hooks:
                self.hooks.emit(
                    user_id,
                    Phase.PRE_COMPACT,
                    "context.pack",
                    run_id,
                    retained=len(systems) + 1,
                    requiredPreserved=True,
                )
        omitted = {"history": 0, "mid": 0, "long": 0}
        for kind, key, value in optional:
            destination = target_list(kind, key)
            destination.append(copy.deepcopy(value))
            if self.budget.count(render()) > target:
                destination.pop()
                omitted[kind] += 1
        output = render()
        after = self.budget.enforce(output)
        # The model receives exact pending actions and evidence IDs; the original state remains authoritative.
        checkpoint = {
            "plans": payload["midTerm"]["plans"],
            "factRefs": [
                {k: f[k] for k in ("sourceId", "revision", "sha256", "start", "end", "sourceHash")}
                for f in payload["longTerm"]["facts"]
            ],
            "historyRefs": [entry["ref"] for entry in reversed(selected_history)],
            "archiveRefs": [
                {
                    k: e[k]
                    for k in ("threadId", "messageIndex", "start", "end", "sha256", "sourceHash")
                }
                for e in payload["midTerm"].get("archive", [])
            ],
            "historyCount": len(selected_history),
            "historyHash": digest(encoded(list(reversed(selected_history)))),
            "originalThreadHash": digest(encoded(thread["messages"])),
            "originalMessageCount": len(thread["messages"]),
            "skill": skill_pin,
        }
        stats = {
            "counter": self.budget.method,
            "window": self.budget.window,
            "inputLimit": self.budget.limit,
            "outputReserve": self.budget.output,
            "beforeTokens": before,
            "afterTokens": after,
            "compacted": compacted,
            "omitted": omitted,
            "mandatoryTokens": mandatory,
            "historyOmittedTotal": len(thread["messages"]) - len(selected_history),
            "reduction": round(max(0, before - after) / max(1, before), 4),
        }
        sid = uid()
        body = encoded(checkpoint)
        stats_body = encoded(stats)
        with self.store.connect() as db:
            db.execute(
                "INSERT INTO context_snapshots VALUES(?,?,?,?,?,?,?,?)",
                (
                    sid,
                    user_id,
                    thread["id"],
                    run_id,
                    now(),
                    stats_body,
                    body,
                    digest(stats_body + "\n" + body),
                ),
            )
            db.execute(
                "DELETE FROM context_snapshots WHERE user_id=? AND id NOT IN (SELECT id FROM context_snapshots WHERE user_id=? ORDER BY created_at DESC,rowid DESC LIMIT 100)",
                (user_id, user_id),
            )
        if compacted and self.hooks:
            self.hooks.emit(user_id, Phase.POST_COMPACT, "context.pack", run_id)
        return output, {"snapshotId": sid, **stats}

    def inventory(self, user_id):
        with self.store.connect() as db:
            rows = db.execute(
                "SELECT * FROM context_snapshots WHERE user_id=? ORDER BY created_at DESC LIMIT 30",
                (user_id,),
            ).fetchall()
        return {
            "counter": self.budget.method,
            "window": self.budget.window,
            "inputLimit": self.budget.limit,
            "snapshots": [
                {
                    "id": r["id"],
                    "threadId": r["thread_id"],
                    "runId": r["run_id"],
                    "at": r["created_at"],
                    **json.loads(r["stats"]),
                    "checkpoint": json.loads(r["checkpoint"]),
                }
                for r in rows
                if digest(r["stats"] + "\n" + r["checkpoint"]) == r["sha256"]
            ],
        }

    def evidence(self, user_id, result_id):
        state = self.store.read(user_id)
        for collection in ("toolResults", "resumes", "jobs", "applications", "interviews"):
            item = next((r for r in state[collection] if r["id"] == result_id), None)
            if item:
                return {
                    "collection": collection,
                    "resultId": result_id,
                    "data": item,
                    "trust": (
                        "untrusted_external"
                        if item.get("tool") in ("web.search", "web.page.read")
                        else "account_record"
                    ),
                }
        raise HarnessError("Evidence record not found.", 404)

    def history_source(self, user_id, snapshot_id, index):
        with self.store.connect() as db:
            row = db.execute(
                "SELECT * FROM context_snapshots WHERE user_id=? AND id=?", (user_id, snapshot_id)
            ).fetchone()
        if not row:
            raise HarnessError("Context snapshot not found.", 404)
        if digest(row["stats"] + "\n" + row["checkpoint"]) != row["sha256"]:
            raise HarnessError("Context snapshot integrity check failed.", 409)
        checkpoint = json.loads(row["checkpoint"])
        state = self.store.read(user_id)
        thread = next((t for t in state["threads"] if t["id"] == row["thread_id"]), None)
        count = checkpoint["originalMessageCount"]
        if (
            not thread
            or len(thread["messages"]) < count
            or digest(encoded(thread["messages"][:count])) != checkpoint["originalThreadHash"]
        ):
            raise HarnessError("Original conversation snapshot changed.", 409)
        if not 0 <= index < count:
            raise HarnessError("History source not found.", 404)
        return {
            "threadId": thread["id"],
            "messageIndex": index,
            "message": thread["messages"][index],
            "trust": "historical_unverified",
        }
