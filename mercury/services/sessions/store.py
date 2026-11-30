"""Local conversation storage keyed by the canonical workspace path."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from mercury.tools.contracts import ToolCall


class Sessions:
    def __init__(self, path: Path, workspace: Path):
        self.path = path
        self.workspace = str(workspace)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    workspace TEXT NOT NULL,
                    updated INTEGER NOT NULL,
                    history TEXT NOT NULL,
                    revision INTEGER NOT NULL
                )
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS sessions_workspace ON sessions(workspace, updated)"
            )

    def read(self, selector):
        with closing(sqlite3.connect(self.path)) as db:
            if selector == "latest":
                row = db.execute(
                    "SELECT id, revision, history FROM sessions WHERE workspace = ? "
                    "ORDER BY updated DESC, rowid DESC LIMIT 1",
                    (self.workspace,),
                ).fetchone()
            else:
                row = db.execute(
                    "SELECT id, revision, history FROM sessions WHERE workspace = ? AND id = ?",
                    (self.workspace, selector),
                ).fetchone()
        if row is None:
            raise ValueError("No matching session for this workspace.")
        session_id, revision, payload = row
        return session_id, revision, json.loads(payload)

    def load(self, selector, *, include_subtasks=False):
        session_id, revision, saved = self.read(selector)
        if isinstance(saved, list):
            result = (session_id, revision, saved, False, [])
            return (*result, []) if include_subtasks else result
        history = saved["history"]
        if pending := saved.get("pending"):
            history = [*history, recover_turn(pending)]
        result = (session_id, revision, history, saved["plan"], saved.get("tasks", []))
        return (*result, saved.get("subtasks", [])) if include_subtasks else result

    def list(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(
                "SELECT id, datetime(updated / 1000000, 'unixepoch') FROM sessions "
                "WHERE workspace = ? ORDER BY updated DESC, rowid DESC LIMIT 20",
                (self.workspace,),
            ).fetchall()

    def save(
        self, session_id, revision, history, plan=False, tasks=None, *, pending=None, subtasks=None
    ):
        from time import time_ns

        updated = time_ns() // 1000
        encoded = json.dumps(
            {
                "history": history,
                "plan": plan,
                "tasks": tasks or [],
                "pending": pending,
                "subtasks": subtasks or [],
            }
        )
        with closing(sqlite3.connect(self.path)) as db, db:
            if session_id is None:
                session_id = uuid4().hex
                db.execute(
                    "INSERT INTO sessions VALUES (?, ?, ?, ?, 1)",
                    (session_id, self.workspace, updated, encoded),
                )
                return session_id, 1
            result = db.execute(
                "UPDATE sessions SET history = ?, updated = ?, revision = revision + 1 "
                "WHERE id = ? AND workspace = ? AND revision = ?",
                (encoded, updated, session_id, self.workspace, revision),
            )
            if result.rowcount != 1:
                raise ValueError("This session changed elsewhere. Resume the latest saved version.")
            return session_id, revision + 1

    def update_subtasks(self, session_id, revision, subtasks):
        with closing(sqlite3.connect(self.path)) as db, db:
            result = db.execute(
                "UPDATE sessions SET history = json_set(history, '$.subtasks', json(?)), "
                "revision = revision + 1 WHERE id = ? AND workspace = ? AND revision = ?",
                (json.dumps(subtasks), session_id, self.workspace, revision),
            )
            if result.rowcount != 1:
                raise ValueError("This session changed elsewhere. Subtask updates were not saved.")
            return revision + 1


def recover_turn(pending):
    messages = list(pending["messages"])
    if messages[-1]["role"] == "assistant":
        request, _ = ToolCall.parse(messages[-1]["content"])
        if request is not None:
            executing = pending["executing"]
            messages.append(
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "toolResult": request.tool,
                            "outcome": "outcome_unknown" if executing else "requested_only",
                            "data": {"outcomeVerified": False},
                        }
                    ),
                }
            )
    messages.append(
        {
            "role": "assistant",
            "content": "Recovered interrupted turn. Recheck operations with unknown outcomes "
            "against the workspace before retrying.",
        }
    )
    return messages
