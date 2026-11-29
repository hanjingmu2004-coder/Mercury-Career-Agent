"""Outcome-grounded procedural memory, separate from personal facts."""

import json
from mercury.context.memory import encoded, terms
from mercury.execution.runtime import digest, now, HarnessError

RULES = {
    "fit_review": "Assess verified resume-to-role keyword overlap before tailoring. Review gaps without inventing experience.",
    "read_recovery": "A read-only step recovered after a failure. Inspect provider state and receipts before a bounded, separately approved retry.",
    "policy_recovery": "A previously blocked step later completed. Recheck current tool policy and prerequisites before approving execution.",
}
KIND = "reflection_lesson"


class ReflectionMemory:
    def __init__(self, memory):
        self.memory = memory
        self.store = memory.store
        with self.store.connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS reflection_observations (
                    user_id TEXT NOT NULL REFERENCES users(id),
                    source_id TEXT NOT NULL REFERENCES memory_sources(id),
                    plan_id TEXT NOT NULL, step_id TEXT NOT NULL, rule TEXT NOT NULL,
                    evidence TEXT NOT NULL, sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, plan_id, step_id, rule)
                );
                CREATE INDEX IF NOT EXISTS reflection_source ON reflection_observations(user_id,source_id);
            """
            )

    def enabled(self, user_id):
        cfg = self.memory.settings(user_id)
        return cfg["longEnabled"] and cfg.get("reflectionEnabled", True)

    @staticmethod
    def receipt(state, plan, step):
        evidence = plan.get("evidence", {}).get(step["id"])
        if step["status"] != "completed" or not evidence or evidence["tool"] != step["tool"]:
            return None
        if not any(
            run["status"] == "completed"
            and any(
                event["type"] == "verification.passed"
                and event.get("resultId") == evidence["resultId"]
                for event in run.get("events", [])
            )
            for run in state.get("runs", [])
        ):
            return None
        # Only typed, verified read receipts may become durable procedural observations.
        return next(
            (
                r
                for r in state["toolResults"]
                if r["id"] == evidence["resultId"] and r["tool"] == step["tool"]
            ),
            None,
        )

    def learn(self, user_id, plan_id):
        if not self.enabled(user_id):
            return
        # Read the committed plan and insert evidence/source atomically. No model or vector call here.
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state FROM users WHERE id=?", (user_id,)).fetchone()
            if not row:
                return
            state = json.loads(row["state"])
            plan = next((p for p in state.get("plans", []) if p["id"] == plan_id), None)
            if not plan:
                return
            for step in plan["steps"]:
                if step["tool"] not in ("resumes.match", "jobs.search"):
                    continue
                receipt = self.receipt(state, plan, step)
                if not receipt:
                    continue
                rules = []
                reflections = plan.get("reflections", [])
                if step["tool"] == "resumes.match" and any(
                    r["kind"] == "observed_fit" and step["id"] in r["steps"] for r in reflections
                ):
                    if isinstance(receipt.get("data", {}).get("score"), (int, float)):
                        rules.append("fit_review")
                if step.get("attempts", 0) > 1 and any(
                    r["kind"] == "execution_failure" and step["id"] in r["steps"]
                    for r in reflections
                ):
                    rules.append("read_recovery")
                if step["id"] in plan.get("previouslyBlocked", []):
                    rules.append("policy_recovery")
                for rule in rules:
                    key = f"reflection:{plan['objective']}:{step['tool']}:{rule}"
                    existing = db.execute(
                        "SELECT id,active FROM memory_sources WHERE user_id=? AND source_key=? ORDER BY revision DESC LIMIT 1",
                        (user_id, key),
                    ).fetchone()
                    if existing and not existing["active"]:
                        continue  # An explicit exclusion is sticky.
                    source_id = (
                        existing["id"]
                        if existing
                        else self.memory._insert(
                            db,
                            user_id,
                            key,
                            KIND,
                            rule,
                            f"{plan['objective']} {step['tool']}: {RULES[rule]}",
                        )
                    )
                    evidence = encoded(
                        {
                            "planId": plan_id,
                            "stepId": step["id"],
                            "rule": rule,
                            "tool": step["tool"],
                            "objective": plan["objective"],
                            "receiptId": receipt["id"],
                            "receiptHash": digest(encoded(receipt)),
                            "skill": step.get("skill"),
                        }
                    )
                    db.execute(
                        "INSERT OR IGNORE INTO reflection_observations VALUES(?,?,?,?,?,?,?,?)",
                        (
                            user_id,
                            source_id,
                            plan_id,
                            step["id"],
                            rule,
                            evidence,
                            digest(evidence),
                            now(),
                        ),
                    )

    def recall(self, user_id, objective="", tools=(), budget=2500):
        if not self.enabled(user_id):
            return {"lessons": [], "disabled": True, "retrieval": "disabled"}
        query = " ".join([objective, *sorted(set(tools))]).strip() or "career planning reflection"
        state = self.store.read(user_id)
        # Reconcile a bounded recent window so a failed observer does not permanently lose learning.
        for plan in state.get("plans", [])[-10:]:
            self.learn(user_id, plan["id"])
        with self.store.connect() as db:
            rows = db.execute(
                "SELECT s.id,s.raw,s.sha256,s.label,c.id AS chunk_id,c.text,c.sha256 AS chunk_hash,c.start_offset,c.end_offset "
                "FROM memory_sources s JOIN memory_chunks c ON c.source_id=s.id "
                "WHERE s.user_id=? AND s.active=1 AND s.kind=? ORDER BY c.id DESC LIMIT 100",
                (user_id, KIND),
            ).fetchall()
            observations = db.execute(
                "SELECT * FROM reflection_observations WHERE user_id=? ORDER BY created_at DESC LIMIT 500",
                (user_id,),
            ).fetchall()
        if not rows:
            return {"lessons": [], "retrieval": "lexical"}
        semantic = self.memory.vector.search(user_id, query)
        ranks = {chunk: i for i, chunk in enumerate(semantic)}
        plans = {p["id"]: p for p in state.get("plans", [])}
        supported = {}
        for row in observations:
            if digest(row["evidence"]) != row["sha256"]:
                continue
            e = json.loads(row["evidence"])
            plan = plans.get(row["plan_id"])
            if (
                not plan
                or e["planId"] != row["plan_id"]
                or e["stepId"] != row["step_id"]
                or e["rule"] != row["rule"]
            ):
                continue
            step = next((s for s in plan["steps"] if s["id"] == e["stepId"]), None)
            receipt = self.receipt(state, plan, step) if step else None
            if (
                not receipt
                or receipt["id"] != e["receiptId"]
                or digest(encoded(receipt)) != e["receiptHash"]
            ):
                continue
            if (
                e["tool"] != step["tool"]
                or e["objective"] != plan["objective"]
                or e["rule"] not in RULES
                or ("skill" in e and e["skill"] != step.get("skill"))
            ):
                continue
            if tools and e["tool"] not in tools:
                continue
            supported.setdefault(row["source_id"], []).append(e)
        result = {
            "lessons": [],
            "retrieval": (
                "mem0-hybrid"
                if any(r["chunk_id"] in ranks and r["id"] in supported for r in rows)
                else "lexical"
            ),
        }
        seen = set()
        token_set = set(terms(query))
        for row in sorted(
            rows,
            key=lambda r: (
                len(set(terms(r["text"])) & token_set),
                -ranks.get(r["chunk_id"], 1000),
                r["chunk_id"],
            ),
            reverse=True,
        ):
            sid = row["id"]
            if sid in seen or sid not in supported:
                continue
            support = supported[sid]
            e = support[0]
            if (
                row["raw"] != f"{e['objective']} {e['tool']}: {RULES[e['rule']]}"
                or digest(row["raw"]) != row["sha256"]
                or digest(row["text"]) != row["chunk_hash"]
                or row["raw"][row["start_offset"] : row["end_offset"]] != row["text"]
            ):
                continue
            lesson = {
                "sourceId": sid,
                "rule": e["rule"],
                "tool": e["tool"],
                "objective": e["objective"],
                "text": row["text"],
                "sha256": row["chunk_hash"],
                "sourceHash": row["sha256"],
                "supportCount": len(support),
                "evidence": support[:3],
                "trust": "procedural_advice",
            }
            result["lessons"].append(lesson)
            if len(encoded(result)) > budget:
                result["lessons"].pop()
                continue
            seen.add(sid)
            if len(result["lessons"]) >= 5:
                break
        return result

    def forget(self, user_id, source_id):
        with self.store.connect() as db:
            changed = db.execute(
                "UPDATE memory_sources SET active=0 WHERE id=? AND user_id=? AND kind=? AND active=1",
                (source_id, user_id, KIND),
            )
            if changed.rowcount != 1:
                raise HarnessError("Active reflection lesson not found.", 404)
        return {"ok": True, "excludedFromRecall": True}
