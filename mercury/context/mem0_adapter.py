"""Mem0 OSS semantic index. SQLite remains authoritative; vectors are disposable derived data."""

from __future__ import annotations
import os
import threading
from time import monotonic
import httpx
from mercury.execution.runtime import digest, now


class Mem0Index:
    def __init__(self, store, settings, client=None):
        self.store = store
        self.settings = settings
        self._client = client
        self.lock = threading.RLock()
        self.work_lock = threading.Lock()
        self.retry_at = 0
        self.error = None
        self.inflight = {}
        self.cache = {}
        self.enabled = settings.memory_backend == "mem0"
        self.namespace = digest(
            settings.memory_embed_model + ":" + str(settings.memory_embed_dim) + ":v1"
        )[:16]
        self.root = store.database.parent / (store.database.stem + "-mem0")
        with store.connect() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS memory_vector_index (chunk_id INTEGER NOT NULL REFERENCES memory_chunks(id), namespace TEXT NOT NULL, vector_id TEXT NOT NULL, indexed_at TEXT NOT NULL, PRIMARY KEY(chunk_id,namespace), UNIQUE(namespace,vector_id))"""
            )

    def client(self):
        if self._client is None:
            # Local, explicitly configured services; no hosted Mem0 account or telemetry.
            os.environ["MEM0_TELEMETRY"] = "false"
            self.root.mkdir(parents=True, exist_ok=True)
            os.environ.setdefault("MEM0_DIR", str(self.root))
            # Verify the configured local model before Mem0's constructor can auto-pull it.
            with httpx.Client(timeout=5, trust_env=False) as http:
                response = http.get(self.settings.ollama_url.rstrip("/") + "/api/tags")
                response.raise_for_status()
                models = response.json().get("models", [])
                names = {m.get("name") or m.get("model") for m in models}
                wanted = (
                    self.settings.memory_embed_model
                    if ":" in self.settings.memory_embed_model
                    else self.settings.memory_embed_model + ":latest"
                )
                if wanted not in names:
                    raise RuntimeError("Configured embedding model is not installed in Ollama")
            from mem0 import Memory

            self._client = Memory.from_config(
                {
                    "vector_store": {
                        "provider": "qdrant",
                        "config": {
                            "collection_name": "mercury_" + self.namespace,
                            "path": str(self.root / "qdrant"),
                            "embedding_model_dims": self.settings.memory_embed_dim,
                        },
                    },
                    "llm": {
                        "provider": "ollama",
                        "config": {
                            "model": self.settings.memory_llm_model,
                            "ollama_base_url": self.settings.ollama_url,
                            "temperature": 0,
                        },
                    },
                    "embedder": {
                        "provider": "ollama",
                        "config": {
                            "model": self.settings.memory_embed_model,
                            "ollama_base_url": self.settings.ollama_url,
                            "embedding_dims": self.settings.memory_embed_dim,
                        },
                    },
                    "history_db_path": str(self.root / "history.sqlite3"),
                }
            )
        return self._client

    @staticmethod
    def results(value):
        return (
            value.get("results", [])
            if isinstance(value, dict)
            else value if isinstance(value, list) else []
        )

    def status(self, user_id):
        with self.store.connect() as db:
            active = db.execute(
                "SELECT COUNT(*) FROM memory_chunks c JOIN memory_sources s ON s.id=c.source_id WHERE s.user_id=? AND s.active=1",
                (user_id,),
            ).fetchone()[0]
            indexed = db.execute(
                "SELECT COUNT(*) FROM memory_vector_index v JOIN memory_chunks c ON c.id=v.chunk_id JOIN memory_sources s ON s.id=c.source_id WHERE s.user_id=? AND s.active=1 AND v.namespace=?",
                (user_id, self.namespace),
            ).fetchone()[0]
        with self.work_lock:
            loading = user_id in self.inflight
        return {
            "backend": "Mem0 OSS + Qdrant" if self.enabled else "SQLite FTS5",
            "status": (
                (
                    "indexing"
                    if loading
                    else (
                        "fallback" if self.error else "ready" if self._client else "not_initialized"
                    )
                )
                if self.enabled
                else "disabled"
            ),
            "indexedChunks": indexed,
            "activeChunks": active,
            "errorType": self.error,
            "embeddingModel": self.settings.memory_embed_model,
        }

    def sync(self, user_id, client):
        # Never hold the SQLite transaction while calling an embedding service.
        with self.store.connect() as db:
            stale = db.execute(
                "SELECT v.chunk_id,v.vector_id FROM memory_vector_index v JOIN memory_chunks c ON c.id=v.chunk_id JOIN memory_sources s ON s.id=c.source_id WHERE s.user_id=? AND s.active=0 AND v.namespace=? LIMIT ?",
                (user_id, self.namespace, self.settings.memory_index_batch),
            ).fetchall()
            pending = db.execute(
                """SELECT c.id,c.text,c.sha256,c.start_offset,c.end_offset,s.raw,s.id AS source_id,s.revision,s.sha256 AS source_hash,s.kind FROM memory_chunks c JOIN memory_sources s ON s.id=c.source_id LEFT JOIN memory_vector_index v ON v.chunk_id=c.id AND v.namespace=? WHERE s.user_id=? AND s.active=1 AND v.chunk_id IS NULL ORDER BY c.id DESC LIMIT ?""",
                (self.namespace, user_id, self.settings.memory_index_batch),
            ).fetchall()
        for row in stale:
            client.delete(row["vector_id"])
            with self.store.connect() as db:
                db.execute(
                    "DELETE FROM memory_vector_index WHERE chunk_id=? AND namespace=?",
                    (row["chunk_id"], self.namespace),
                )
        for row in pending:
            if (
                digest(row["text"]) != row["sha256"]
                or digest(row["raw"]) != row["source_hash"]
                or row["raw"][row["start_offset"] : row["end_offset"]] != row["text"]
            ):
                continue
            # infer=False prevents Mem0 from inventing or rewriting user-confirmed facts.
            result = client.add(
                row["text"],
                user_id=user_id,
                infer=False,
                metadata={
                    "source_id": row["source_id"],
                    "chunk_id": row["id"],
                    "revision": row["revision"],
                    "sha256": row["sha256"],
                    "source_hash": row["source_hash"],
                    "tier": "long",
                    "kind": row["kind"],
                },
            )
            ids = [str(x["id"]) for x in self.results(result) if x.get("id")]
            if not ids:
                raise RuntimeError("Mem0 did not return a memory identifier")
            with self.store.connect() as db:
                db.execute(
                    "INSERT OR IGNORE INTO memory_vector_index VALUES(?,?,?,?)",
                    (row["id"], self.namespace, ids[0], now()),
                )

    def _search(self, user_id, query):
        if not self.enabled or monotonic() < self.retry_at:
            return []
        with self.lock:
            try:
                m = self.client()
                self.sync(user_id, m)
                results = self.results(
                    m.search(
                        query or "career profile and goals", user_id=user_id, limit=60, rerank=False
                    )
                )
                ids = [str(r["id"]) for r in results if r.get("id")]
                self.error = None
                # Trust only vector IDs independently joined to active, account-scoped SQL evidence.
                with self.store.connect() as db:
                    mapped = {
                        str(row["vector_id"]): row["chunk_id"]
                        for row in db.execute(
                            "SELECT v.vector_id,v.chunk_id FROM memory_vector_index v JOIN memory_chunks c ON c.id=v.chunk_id JOIN memory_sources s ON s.id=c.source_id WHERE s.user_id=? AND s.active=1 AND v.namespace=?",
                            (user_id, self.namespace),
                        )
                    }
                return list(dict.fromkeys(mapped[i] for i in ids if i in mapped))
            except Exception as exc:
                self.error = type(exc).__name__
                self.retry_at = monotonic() + 30
                return []

    def search(self, user_id, query, wait_seconds=2.5):
        """Bound foreground latency. A cold local model/index continues in a daemon worker."""
        if not self.enabled:
            return []
        key = (user_id, digest(query or "career profile and goals"))
        with self.work_lock:
            if user_id in self.inflight:
                done = self.inflight[user_id]
            else:
                done = threading.Event()
                self.inflight[user_id] = done

                def worker():
                    try:
                        result = self._search(user_id, query)
                    finally:
                        with self.work_lock:
                            self.cache[key] = locals().get("result", [])
                            if len(self.cache) > 128:
                                self.cache.pop(next(iter(self.cache)))
                            self.inflight.pop(user_id, None)
                            done.set()

                threading.Thread(target=worker, daemon=True).start()
        done.wait(wait_seconds)
        with self.work_lock:
            return list(self.cache.get(key, []))
