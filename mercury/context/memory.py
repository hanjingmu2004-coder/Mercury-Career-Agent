"""C — evidence-preserving, account-scoped memory on SQLite + FTS5.

Compression is extractive, not recursively generated. Raw sources are immutable;
only active versions are eligible for retrieval. No chat/model output is silently
promoted to durable personal facts.
"""

from __future__ import annotations
import json
import re
from mercury.execution.runtime import HarnessError, Settings, digest, now, uid
from mercury.governance.hooks import Phase
from mercury.context.mem0_adapter import Mem0Index
from mercury.context.window import history_content

DEFAULTS = {
    "shortEnabled": True,
    "midEnabled": True,
    "longEnabled": True,
    "reflectionEnabled": True,
    "recentMessages": 12,
    "shortBudget": 12000,
    "midBudget": 6000,
    "longBudget": 8000,
}
VERSION = "extractive-v1"
FIELDS = ("name", "target", "location", "skills", "experience")


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def terms(text):
    en = re.findall(r"[a-z0-9][a-z0-9+#.\-]*", text.lower())
    zh = re.findall(r"[\u3400-\u9fff]+", text)
    return list(
        dict.fromkeys(
            en + [s[i : i + 2] for s in zh for i in range(len(s) - 1)] + [c for s in zh for c in s]
        )
    )


def chunks(raw, limit=420):
    """Return literal, bounded source spans; avoid breaking sentences where possible."""
    pos = 0
    while pos < len(raw):
        end = min(len(raw), pos + limit)
        if end < len(raw):
            boundary = max(
                raw.rfind(mark, pos + limit // 2, end)
                for mark in ("\n", "。", "；", ";", "!", "?", ". ")
            )
            if boundary > pos:
                end = boundary + 1
        a, b = pos, end
        while a < b and raw[a].isspace():
            a += 1
        while b > a and raw[b - 1].isspace():
            b -= 1
        if a < b:
            yield a, b, raw[a:b]
        pos = end


class MemoryService:
    def __init__(self, store, settings=None, mem0_client=None):
        self.store = store
        self.hooks = None
        with store.connect() as db:
            db.executescript(
                """
            CREATE TABLE IF NOT EXISTS memory_settings (user_id TEXT PRIMARY KEY REFERENCES users(id), value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS memory_sources (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), source_key TEXT NOT NULL, kind TEXT NOT NULL, label TEXT NOT NULL, revision INTEGER NOT NULL, raw TEXT NOT NULL, sha256 TEXT NOT NULL, active INTEGER NOT NULL, created_at TEXT NOT NULL, UNIQUE(user_id,source_key,revision));
            CREATE INDEX IF NOT EXISTS memory_sources_scope ON memory_sources(user_id,active,source_key);
            CREATE TABLE IF NOT EXISTS memory_chunks (id INTEGER PRIMARY KEY,source_id TEXT NOT NULL REFERENCES memory_sources(id),start_offset INTEGER NOT NULL,end_offset INTEGER NOT NULL,text TEXT NOT NULL,sha256 TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS memory_chunks_source ON memory_chunks(source_id);
            CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(tokens,content='',tokenize='unicode61');
            CREATE TABLE IF NOT EXISTS memory_checkpoints (user_id TEXT NOT NULL REFERENCES users(id),thread_id TEXT NOT NULL,start_index INTEGER NOT NULL,end_index INTEGER NOT NULL,source_hash TEXT NOT NULL,algorithm TEXT NOT NULL,summary TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(user_id,thread_id,start_index,end_index));
            """
            )
        self.vector = Mem0Index(store, settings or Settings.from_env(), mem0_client)
        from mercury.context.reflection_memory import ReflectionMemory

        self.reflection = ReflectionMemory(self)

    def settings(self, user_id):
        with self.store.connect() as db:
            r = db.execute(
                "SELECT value FROM memory_settings WHERE user_id=?", (user_id,)
            ).fetchone()
        return {**DEFAULTS, **(json.loads(r["value"]) if r else {})}

    def set_settings(self, user_id, value):
        with self.store.connect() as db:
            db.execute(
                "INSERT INTO memory_settings VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET value=excluded.value",
                (user_id, encoded(value)),
            )
        return value

    def _insert(self, db, user_id, key, kind, label, raw):
        revision = db.execute(
            "SELECT COALESCE(MAX(revision),0)+1 FROM memory_sources WHERE user_id=? AND source_key=?",
            (user_id, key),
        ).fetchone()[0]
        sid = uid()
        sha = digest(raw)
        db.execute(
            "UPDATE memory_sources SET active=0 WHERE user_id=? AND source_key=?", (user_id, key)
        )
        db.execute(
            "INSERT INTO memory_sources VALUES(?,?,?,?,?,?,?,?,?,?)",
            (sid, user_id, key, kind, label, revision, raw, sha, 1, now()),
        )
        for a, b, text in chunks(raw):
            row = db.execute(
                "INSERT INTO memory_chunks(source_id,start_offset,end_offset,text,sha256) VALUES(?,?,?,?,?)",
                (sid, a, b, text, digest(text)),
            )
            db.execute(
                "INSERT INTO memory_fts(rowid,tokens) VALUES(?,?)",
                (row.lastrowid, " ".join(terms(text))),
            )
        return sid

    def sync_profile(self, user_id):
        # Read latest committed profile inside the same write transaction; no stale caller snapshot.
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            r = db.execute("SELECT state FROM users WHERE id=?", (user_id,)).fetchone()
            if not r:
                raise HarnessError("Please sign in.", 401)
            profile = json.loads(r["state"])["profile"]
            for field in FIELDS:
                raw = profile.get(field, "").strip()
                key = "profile:" + field
                old = db.execute(
                    "SELECT sha256 FROM memory_sources WHERE user_id=? AND source_key=? AND active=1",
                    (user_id, key),
                ).fetchone()
                if not raw:
                    db.execute(
                        "UPDATE memory_sources SET active=0 WHERE user_id=? AND source_key=?",
                        (user_id, key),
                    )
                    continue
                if old and old["sha256"] == digest(raw):
                    continue
                self._insert(db, user_id, key, "profile", field, raw)

    def add_note(self, user_id, label, text):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            sid = self._insert(db, user_id, "note:" + uid(), "confirmed_note", label, text)
        return self.source(user_id, sid)

    def revise_note(self, user_id, source_id, text):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            r = db.execute(
                "SELECT * FROM memory_sources WHERE id=? AND user_id=? AND kind=? AND active=1",
                (source_id, user_id, "confirmed_note"),
            ).fetchone()
            if not r:
                raise HarnessError("Active memory note not found.", 404)
            sid = self._insert(db, user_id, r["source_key"], r["kind"], r["label"], text)
        return self.source(user_id, sid)

    def forget_note(self, user_id, source_id):
        with self.store.connect() as db:
            r = db.execute(
                "UPDATE memory_sources SET active=0 WHERE id=? AND user_id=? AND kind=? AND active=1",
                (source_id, user_id, "confirmed_note"),
            )
            if r.rowcount != 1:
                raise HarnessError("Active memory note not found.", 404)
        return {"ok": True, "excludedFromRecall": True}

    def source(self, user_id, source_id):
        with self.store.connect() as db:
            r = db.execute(
                "SELECT id,kind,label,revision,raw,sha256,active,created_at FROM memory_sources WHERE id=? AND user_id=?",
                (source_id, user_id),
            ).fetchone()
        if not r:
            raise HarnessError("Memory source not found.", 404)
        return dict(r)

    def inventory(self, user_id):
        self.sync_profile(user_id)
        with self.store.connect() as db:
            rows = db.execute(
                "SELECT id,kind,label,revision,active,created_at,length(raw) AS characters FROM memory_sources WHERE user_id=? AND kind!='reflection_lesson' ORDER BY created_at DESC",
                (user_id,),
            ).fetchall()
            n = db.execute(
                "SELECT COUNT(*) FROM memory_checkpoints WHERE user_id=?", (user_id,)
            ).fetchone()[0]
            lesson_count = db.execute(
                "SELECT COUNT(*) FROM memory_sources WHERE user_id=? AND kind='reflection_lesson' AND active=1",
                (user_id,),
            ).fetchone()[0]
        return {
            "settings": self.settings(user_id),
            "sources": [dict(r) for r in rows],
            "checkpointCount": n,
            "lessonCount": lesson_count,
            "algorithm": VERSION,
            "database": "SQLite + FTS5 + Qdrant",
            "vector": self.vector.status(user_id),
        }

    def long_context(self, user_id, query, budget):
        """Rank exact excerpts, deduplicate, enforce serialized character budget, preserve citations."""
        self.sync_profile(user_id)
        qs = terms(query)[:32]
        query_terms = set(qs)
        semantic_ids = self.vector.search(user_id, query)
        semantic_rank = {v: i + 1 for i, v in enumerate(semantic_ids)}
        with self.store.connect() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM memory_chunks c JOIN memory_sources s ON s.id=c.source_id WHERE s.user_id=? AND s.active=1 AND s.kind!='reflection_lesson'",
                (user_id,),
            ).fetchone()[0]
            base = "SELECT c.id,c.text,c.start_offset,c.end_offset,c.sha256 AS chunk_hash,s.id AS source_id,s.raw,s.sha256 AS source_hash,s.kind,s.label,s.revision FROM memory_chunks c JOIN memory_sources s ON s.id=c.source_id WHERE s.user_id=? AND s.active=1 AND s.kind!='reflection_lesson'"
            rows = []
            if qs:
                match = " OR ".join('"' + t.replace('"', '""') + '"' for t in qs)
                rows = db.execute(
                    base
                    + " AND c.id IN (SELECT rowid FROM memory_fts WHERE memory_fts MATCH ?) ORDER BY c.id DESC LIMIT 160",
                    (user_id, match),
                ).fetchall()
            semantic = (
                db.execute(
                    base + " AND c.id IN (" + ",".join("?" for _ in semantic_ids) + ")",
                    (user_id, *semantic_ids),
                ).fetchall()
                if semantic_ids
                else []
            )
            # Ensure durable career facts remain available even without lexical matches.
            fallback = db.execute(
                base
                + " ORDER BY CASE WHEN s.source_key IN ('profile:name','profile:target','profile:location') THEN 0 ELSE 1 END,c.id DESC LIMIT 160",
                (user_id,),
            ).fetchall()
        candidates = {r["id"]: r for r in [*rows, *semantic, *fallback]}
        lexical_rank = {
            r["id"]: i + 1
            for i, r in enumerate(
                sorted(
                    candidates.values(),
                    key=lambda r: (len(set(terms(r["text"])) & query_terms), r["id"]),
                    reverse=True,
                )
            )
        }

        def rank(r):
            n = r["id"]
            semantic_score = 1 / (60 + semantic_rank[n]) if n in semantic_rank else 0
            lexical_score = 1 / (60 + lexical_rank[n])
            return (
                r["label"] in ("name", "target", "location") and r["kind"] == "profile",
                semantic_score + lexical_score,
                n,
            )

        ranked = sorted(candidates.values(), key=rank, reverse=True)
        result = {
            "algorithm": VERSION,
            "retrieval": (
                "mem0-hybrid" if any(key in semantic_rank for key in candidates) else "lexical"
            ),
            "facts": [],
            "omittedChunks": count,
            "sourceChunks": count,
            "budgetChars": budget,
        }
        seen = set()
        validated_sources = {}
        for r in ranked:
            sid = r["source_id"]
            if sid not in validated_sources:
                validated_sources[sid] = digest(r["raw"]) == r["source_hash"]
            valid = validated_sources[sid]
            text = r["text"]
            signature = digest(text)
            if (
                not valid
                or signature != r["chunk_hash"]
                or r["raw"][r["start_offset"] : r["end_offset"]] != text
            ):
                continue
            if signature in seen:
                continue
            fact = {
                "text": text,
                "sourceId": sid,
                "kind": r["kind"],
                "label": r["label"],
                "revision": r["revision"],
                "start": r["start_offset"],
                "end": r["end_offset"],
                "sha256": signature,
                "sourceHash": r["source_hash"],
            }
            result["facts"].append(fact)
            result["omittedChunks"] = max(0, count - len(result["facts"]))
            if len(encoded(result)) > budget:
                result["facts"].pop()
                result["omittedChunks"] = max(0, count - len(result["facts"]))
                continue
            seen.add(signature)
        return result

    def checkpoint(self, user_id, thread, settings):
        """Closed blocks of 8 old messages. Each checkpoint is rebuilt from original messages, never from an earlier summary."""
        history = thread["messages"]
        end = max(0, len(history) - settings["recentMessages"])
        if self.hooks and end >= 8:
            self.hooks.emit(
                user_id,
                Phase.PRE_COMPACT,
                "conversation.checkpoint",
                thread["id"],
                retained=settings["recentMessages"],
            )
        blocks = []
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for start in range(0, end - 7, 8):
                stop = start + 8
                source = history[start:stop]
                sha = digest(encoded(source))
                record = db.execute(
                    "SELECT source_hash,algorithm,summary FROM memory_checkpoints WHERE user_id=? AND thread_id=? AND start_index=? AND end_index=?",
                    (user_id, thread["id"], start, stop),
                ).fetchone()
                summary = (
                    json.loads(record["summary"])
                    if record and record["source_hash"] == sha and record["algorithm"] == VERSION
                    else None
                )
                if summary and not all(
                    start <= e["messageIndex"] < stop
                    and history[e["messageIndex"]]["role"] == "user"
                    and history[e["messageIndex"]]["content"][e["start"] : e["end"]] == e["text"]
                    and digest(e["text"]) == e["sha256"]
                    for e in summary["excerpts"]
                ):
                    summary = None
                if summary is None:
                    excerpts = []
                    for offset, m in enumerate(source):
                        if m.get("role") != "user":
                            continue
                        for a, b, text in list(chunks(m["content"], 240))[:2]:
                            excerpts.append(
                                {
                                    "messageIndex": start + offset,
                                    "start": a,
                                    "end": b,
                                    "text": text,
                                    "sha256": digest(text),
                                    "role": "user",
                                }
                            )
                    summary = {
                        "threadId": thread["id"],
                        "from": start,
                        "to": stop,
                        "sourceHash": sha,
                        "excerpts": excerpts,
                        "unverifiedConversation": True,
                    }
                    db.execute(
                        "INSERT INTO memory_checkpoints VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(user_id,thread_id,start_index,end_index) DO UPDATE SET source_hash=excluded.source_hash,algorithm=excluded.algorithm,summary=excluded.summary,created_at=excluded.created_at",
                        (user_id, thread["id"], start, stop, sha, VERSION, encoded(summary), now()),
                    )
                blocks.append(summary)
        # Unsealed tail remains recallable without persisting a partial checkpoint.
        start = (end // 8) * 8
        if start < end:
            source = history[start:end]
            excerpts = []
            for offset, m in enumerate(source):
                if m.get("role") == "user":
                    for a, b, text in list(chunks(m["content"], 240))[:2]:
                        excerpts.append(
                            {
                                "messageIndex": start + offset,
                                "start": a,
                                "end": b,
                                "text": text,
                                "sha256": digest(text),
                                "role": "user",
                            }
                        )
            blocks.append(
                {
                    "threadId": thread["id"],
                    "from": start,
                    "to": end,
                    "sourceHash": digest(encoded(source)),
                    "excerpts": excerpts,
                    "unverifiedConversation": True,
                }
            )
        if self.hooks and end >= 8:
            self.hooks.emit(user_id, Phase.POST_COMPACT, "conversation.checkpoint", thread["id"])
        return blocks

    def context(self, user_id, state, thread, query):
        settings = self.settings(user_id)
        history = []
        short_refs = []
        used = 0
        if settings["shortEnabled"]:
            start = max(0, len(thread["messages"]) - settings["recentMessages"])
            for index in range(len(thread["messages"]) - 1, start - 1, -1):
                m = thread["messages"][index]
                if m["role"] not in ("user", "assistant"):
                    continue
                text = history_content(state, m)
                remaining = settings["shortBudget"] - used
                if remaining <= 0:
                    break
                entry = {"role": m["role"], "content": text}
                if len(encoded([entry, *history])) > settings["shortBudget"]:
                    # Keep the original message in storage. Never cut a constraint mid-sentence.
                    continue
                history.insert(0, entry)
                short_refs.insert(0, {"messageIndex": index, "sha256": digest(encoded(m))})
                used = len(encoded(history))
        mid = {
            "workflows": [],
            "plans": [],
            "applications": [],
            "resumes": [],
            "jobs": [],
            "archive": [],
        }
        if settings["midEnabled"]:
            items = []
            for plan in reversed(state.get("plans", [])[-10:]):
                if plan["status"] not in ("completed", "cancelled"):
                    items.append(
                        (
                            "plans",
                            {
                                "id": plan["id"],
                                "objective": plan["objective"],
                                "status": plan["status"],
                                "revision": plan["revision"],
                                "completedEvidence": list(plan["evidence"]),
                                "skills": [
                                    {"name": s["name"], "version": s["version"]}
                                    for s in plan.get("skills", [])[:16]
                                ],
                                "reflectionNotes": [
                                    {
                                        "kind": r["kind"],
                                        "steps": r["steps"],
                                        "feedback": r["feedback"][:300],
                                        "trust": "procedural_advice",
                                    }
                                    for r in plan.get("reflections", [])[-3:]
                                    if r["kind"] != "model_advice"
                                ],
                                "nextStep": next(
                                    (
                                        key
                                        for key in plan["search"]["order"]
                                        if key not in plan["evidence"]
                                    ),
                                    None,
                                ),
                            },
                        )
                    )
            for w in reversed(state["workflows"]):
                if w["status"] not in ("completed", "cancelled"):
                    items.append(
                        (
                            "workflows",
                            {
                                "id": w["id"],
                                "name": w["name"],
                                "status": w["status"],
                                "nextStep": w["steps"][w["cursor"]]["key"],
                                "refs": w["refs"],
                            },
                        )
                    )
            for a in reversed(state["applications"][-20:]):
                items.append(
                    ("applications", {k: a[k] for k in ("id", "jobId", "resumeId", "status")})
                )
            for r in reversed(state["resumes"][-20:]):
                items.append(("resumes", {k: r[k] for k in ("id", "name", "jobId")}))
            for j in reversed(state["jobs"][-20:]):
                items.append(("jobs", {k: j[k] for k in ("id", "title", "company")}))
            blocks = self.checkpoint(user_id, thread, settings)
            q = set(terms(query))
            excerpts = [
                {"threadId": b["threadId"], "sourceHash": b["sourceHash"], **e}
                for b in blocks
                for e in b["excerpts"]
            ]
            excerpts.sort(
                key=lambda e: (len(set(terms(e["text"])) & q), e["messageIndex"]), reverse=True
            )
            for e in excerpts:
                items.append(("archive", e))
            for collection, item in items:
                mid[collection].append(item)
                if len(encoded(mid)) > settings["midBudget"]:
                    mid[collection].pop()
        long = (
            self.long_context(user_id, query, settings["longBudget"])
            if settings["longEnabled"]
            else {"facts": [], "disabled": True}
        )
        return {
            "shortTerm": history,
            "shortRefs": short_refs,
            "midTerm": mid,
            "longTerm": long,
            "settings": settings,
        }
