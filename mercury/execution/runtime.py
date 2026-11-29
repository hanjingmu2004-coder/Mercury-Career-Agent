"""E — configuration, bounded execution and durable account-scoped storage."""

from __future__ import annotations
import contextlib
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from mercury.execution.config import ROOT, Settings


def uid():
    return str(uuid.uuid4())


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1, dklen=64).hex()


class HarnessError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def initial_state(name):
    return {
        "profile": {"name": name, "target": "", "location": "", "skills": "", "experience": ""},
        "resumes": [],
        "jobs": [],
        "applications": [],
        "interviews": [],
        "threads": [],
        "runs": [],
        "workflows": [],
        "plans": [],
        "executionGrants": [],
        "toolApprovals": [],
        "toolResults": [],
        "formDrafts": [],
        "toolPolicy": {},
        "skillPolicy": {},
    }


def migrate_state(state):
    for key in (
        "workflows",
        "plans",
        "executionGrants",
        "toolApprovals",
        "toolResults",
        "formDrafts",
    ):
        state.setdefault(key, [])
    state.setdefault("toolPolicy", {})
    state.setdefault("skillPolicy", {})
    return state


class Store:
    def __init__(self, database):
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(
                "CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL, salt TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL); CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expires REAL NOT NULL);"
            )

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA busy_timeout=10000")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def register(self, email, name, password):
        user = {"id": uid(), "email": email, "name": name}
        salt = secrets.token_hex(16)
        hashed = password_hash(password, salt)
        try:
            with self.connect() as db:
                db.execute(
                    "INSERT INTO users VALUES(?,?,?,?,?,?)",
                    (user["id"], email, name, salt, hashed, json.dumps(initial_state(name))),
                )
        except sqlite3.IntegrityError:
            raise HarnessError("Account already exists.", 409)
        return user

    def login(self, email, password):
        with self.connect() as db:
            row = db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        hashed = password_hash(password, row["salt"] if row else "unused-salt")
        if not row or not hmac.compare_digest(hashed, row["digest"]):
            raise HarnessError("Invalid email or password.", 401)
        return {k: row[k] for k in ("id", "email", "name")}

    def session(self, user_id):
        token = secrets.token_hex(32)
        with self.connect() as db:
            db.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
            db.execute(
                "INSERT INTO sessions VALUES(?,?,?)", (digest(token), user_id, time.time() + 604800)
            )
        return token

    def user(self, token):
        if not token:
            return None
        with self.connect() as db:
            row = db.execute(
                "SELECT u.id,u.name,u.email FROM users u JOIN sessions s ON s.user_id=u.id WHERE s.token=? AND s.expires>?",
                (digest(token), time.time()),
            ).fetchone()
        return dict(row) if row else None

    def logout(self, token):
        if token:
            with self.connect() as db:
                db.execute("DELETE FROM sessions WHERE token=?", (digest(token),))

    def read(self, user_id):
        with self.connect() as db:
            row = db.execute("SELECT state FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            raise HarnessError("Please sign in.", 401)
        return migrate_state(json.loads(row["state"]))

    def mutate(self, user_id, operation):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state FROM users WHERE id=?", (user_id,)).fetchone()
            if not row:
                raise HarnessError("Please sign in.", 401)
            state = migrate_state(json.loads(row["state"]))
            result = operation(state)
            db.execute(
                "UPDATE users SET state=? WHERE id=?",
                (json.dumps(state, ensure_ascii=False), user_id),
            )
            return result

    def delete_thread(self, user_id, thread_id):
        """Remove an owned conversation and its derived context, preserving career artifacts."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state FROM users WHERE id=?", (user_id,)).fetchone()
            if not row:
                raise HarnessError("Please sign in.", 401)
            state = migrate_state(json.loads(row["state"]))
            if not any(t["id"] == thread_id for t in state["threads"]):
                raise HarnessError("Conversation not found.", 404)
            if any(
                r.get("threadId") == thread_id and r["status"] == "running" for r in state["runs"]
            ):
                raise HarnessError("Wait for the current action to complete.", 409)
            state["threads"] = [t for t in state["threads"] if t["id"] != thread_id]
            db.execute(
                "UPDATE users SET state=? WHERE id=?",
                (json.dumps(state, ensure_ascii=False), user_id),
            )
            db.execute(
                "DELETE FROM memory_checkpoints WHERE user_id=? AND thread_id=?",
                (user_id, thread_id),
            )
            db.execute(
                "DELETE FROM context_snapshots WHERE user_id=? AND thread_id=?",
                (user_id, thread_id),
            )
            return {"ok": True, "threadId": thread_id}
