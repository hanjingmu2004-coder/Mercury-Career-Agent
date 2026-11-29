import os
import pytest
from mercury.execution.runtime import Store, Settings
from mercury.context.memory import MemoryService


class FakeMem0:
    def __init__(self):
        self.rows = {}
        self.deleted = []

    def add(self, text, *, user_id, infer, metadata):
        assert infer is False
        key = str(len(self.rows) + len(self.deleted) + 1)
        self.rows[key] = {"id": key, "memory": text, "user_id": user_id, "metadata": metadata}
        return {"results": [{"id": key}]}

    def delete(self, key):
        self.deleted.append(key)
        self.rows.pop(key, None)

    def search(self, query, *, user_id, limit, rerank):
        assert not rerank
        # Deliberately return unrelated tenant IDs; SQL scope must reject them.
        return {"results": list(reversed(list(self.rows.values())))}


def make_memory(tmp_path, client=None):
    settings = Settings(database=tmp_path / "mem.sqlite3")
    store = Store(settings.database)
    a = store.register("a@example.test", "Alpha", "password123")
    b = store.register("b@example.test", "Beta", "password123")
    return store, MemoryService(store, settings, client), a["id"], b["id"]


def test_mem0_hybrid_provenance(tmp_path):
    fake = FakeMem0()
    store, m, a, b = make_memory(tmp_path, fake)
    foreign = m.add_note(b, "Other", "Private other-account note")
    m.long_context(b, "private", 8000)
    note = m.add_note(a, "Skill", "Built retrieval pipelines with Python.")
    r = m.long_context(a, "semantic search", 8000)
    assert r["retrieval"] == "mem0-hybrid"
    assert any(x["sourceId"] == note["id"] for x in r["facts"])
    assert all(x["sourceId"] != foreign["id"] for x in r["facts"])
    assert m.vector.status(a)["indexedChunks"] > 0
    before = len(fake.rows)
    m.long_context(a, "semantic search", 8000)
    assert len(fake.rows) == before
    revised = m.revise_note(a, note["id"], "Built retrieval pipelines with Rust.")
    r = m.long_context(a, "Python", 8000)
    assert note["id"] not in {x["sourceId"] for x in r["facts"]}
    assert revised["id"] in {x["sourceId"] for x in r["facts"]}
    assert fake.deleted
    m.forget_note(a, revised["id"])
    assert revised["id"] not in {x["sourceId"] for x in m.long_context(a, "Rust", 8000)["facts"]}


def test_mem0_failure_fallback(tmp_path):
    class Broken(FakeMem0):
        def add(self, *a, **kw):
            raise ConnectionError("simulated local embedding unavailable")

    store, m, a, b = make_memory(tmp_path, Broken())
    n = m.add_note(a, "Career", "Python engineer")
    r = m.long_context(a, "Python", 8000)
    assert r["retrieval"] == "lexical"
    assert n["id"] in {x["sourceId"] for x in r["facts"]}
    assert m.vector.status(a)["status"] == "fallback"


@pytest.mark.skipif(
    os.getenv("MERCURY_TEST_REAL_MEM0") != "1", reason="requires local Ollama and bge-m3"
)
def test_real_mem0_with_ollama_qdrant(tmp_path):
    store, m, a, b = make_memory(tmp_path)
    n = m.add_note(a, "Skill", "Python retrieval augmented generation and vector databases.")
    client = m.vector.client()
    m.vector.sync(a, client)
    assert m.vector.search(a, "semantic retrieval", wait_seconds=45)
    r = m.long_context(a, "semantic retrieval", 8000)
    assert r["retrieval"] == "mem0-hybrid", m.vector.status(a)
    assert n["id"] in {x["sourceId"] for x in r["facts"]}
    assert m.vector.status(a)["indexedChunks"] > 0


def test_cold_index_does_not_block_chat(tmp_path):
    import threading, time

    gate = threading.Event()

    class Slow(FakeMem0):
        def add(self, *a, **kw):
            gate.wait(5)
            return super().add(*a, **kw)

    store, m, a, b = make_memory(tmp_path, Slow())
    m.add_note(a, "Skill", "Python engineer")
    m.sync_profile(a)
    start = time.monotonic()
    assert m.vector.search(a, "Python", wait_seconds=0.01) == []
    assert time.monotonic() - start < 1
    assert m.vector.status(a)["status"] == "indexing"
    gate.set()
    assert m.vector.search(a, "Python", wait_seconds=5)
