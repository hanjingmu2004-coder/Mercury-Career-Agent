# Mercury Context / Memory architecture (ETCLOVG-C)

## Storage choice

The current product runs on a single local FastAPI instance. **Mem0 OSS** manages semantic memory indexing and retrieval with **Qdrant embedded local storage**. **SQLite** remains the durable source of truth, with separate normalized tables for memory sources, versions, chunks, settings and checkpoints. SQLite FTS5 indexes English terms and Chinese character bigrams for hybrid recall and offline fallback. Ollama `bge-m3:latest` (1024 dimensions) provides local embeddings; `qwen3:8b` is configured as the Mem0 LLM provider. Confirmed facts use `infer=False`, so model-based extraction never overwrites verified evidence. See [Mem0 OSS local configuration](https://github.com/mem0ai/mem0/blob/main/docs/cookbooks/companions/local-companion-ollama.mdx).

| Tier | Runtime semantics | Storage / retrieval | Default context budget |
|---|---|---|---|
| Short | Current conversation, immediately relevant turns | SQLite thread history; newest-first bounded window, supplied to the model in chronological order | 12 messages / 12,000 serialized characters |
| Mid | Cross-conversation task state and prior conversation evidence | Persistent workflows, application and resume/job IDs; incremental archived conversation checkpoints | 6,000 characters |
| Long | Persistent, user-confirmed career facts and preferences | Mem0 + Qdrant semantic retrieval, FTS5 lexical retrieval, rank fusion, versioned SQL evidence and deterministic compression | 8,000 characters |

All budgets are character budgets, not exact model token counts. Final chat also includes the current user request and system instructions. Settings can be changed per account in Console → Memory. Disabling a memory tier excludes it from chat recall; it does not remove records, and explicit career tools may still access relevant user-selected records.

An additional global token-budget estimator now packs the complete chat prompt and protects mandatory input. See [CONTEXT_COMPACTION.md](CONTEXT_COMPACTION.md) for the internal compaction skill, plan checkpoints, evidence references and hard model request limit.

Production evolution: PostgreSQL for concurrent transactional users; a Qdrant server for concurrent semantic retrieval; Redis for ephemeral cache and worker queues. Do not make Redis or the vector index the sole durable source of truth. This local deployment uses the existing Ollama service, not an external paid API. Qdrant local mode is intended for a single application process; do not run multiple Uvicorn workers against the same embedded directory.

## Evidence-preserving long-term compression

1. **Ingest:** profile fields and explicitly confirmed notes only. Model answers and unverified historical conversations never become durable facts automatically.
2. **Version:** store immutable raw text and SHA-256 digest. New revisions deactivate prior revisions, preserving history. Excluding a note from recall does not delete its raw record.
3. **Index:** split each original into exact bounded spans (up to 420 characters), retaining source ID, offset range and excerpt digest. Index normalized terms in FTS5 and exact chunks via Mem0 `add(..., infer=False, user_id=...)`. The SQLite mapping records the vector ID and model namespace. Versions are deactivated in SQL immediately and removed from the current vector index on the next synchronization.
4. **Retrieve:** query Mem0 using the authenticated account ID, then join returned vector IDs to active SQLite evidence using both account and namespace. Fuse semantic rank and lexical rank with reciprocal rank fusion; prioritize core profile fields. Fallback candidates cover core facts even if no match. Deduplicate exact excerpts by digest. The foreground waits at most 2.5 seconds for the semantic worker; cold startup or failure falls back to lexical retrieval while indexing continues. A single request indexes at most 12 new and 12 stale chunks.
5. **Compress:** select exact excerpts under the configured serialized-character budget; no recursive abstractive summary is generated. Track `omittedChunks` explicitly, and do not silently truncate an excerpt after selection.
6. **Verify:** check original-source hash, span offsets, exact text equality, and chunk hash before injecting each recalled item. Each item includes `sourceId`, revision, start/end offsets, chunk hash and source hash. Corrupt chunks are excluded.
7. **Inspect:** recall preview and source viewer show the same original evidence. User-controlled revisions and exclusions correct outdated facts.

Compression is *lossy in recall coverage*, not destructive in storage. For data omitted from model context, the original can be inspected via its source. Exact extractive compression avoids recursive hallucination drift, but cannot prove that a user-confirmed fact is true or that a downstream model will use the evidence accurately. The hash is an integrity check, not a malicious-tamper-proof signature. Model-generated answers still require verification when used for job applications.

## Mid-term checkpoints

- Keep active workflows (cursor, status, result references), recent applications and entity references across all conversations for the same account.
- Archive old conversation turns in closed blocks of eight messages outside the recent-message window. Both the original message range and its hash are recorded. Excerpts are copied only from user turns, marked unverified, and verified against original messages before reuse. The unsealed tail is retrieved without persisting an incomplete block.
- Never summarize a summary. Rebuild a checkpoint from its original source range if the source or algorithm version changes, preventing accumulated compression errors.
- Archive recall is limited to the current thread; job/workflow records and confirmed long-term sources are accessible across threads. This deliberately avoids silently mixing unrelated prior conversations.

## Logical schema

- `memory_settings`: account-specific thresholds and switches.
- `memory_sources`: account, source key, immutable raw value, revision, active flag, SHA-256.
- `memory_chunks`: source ID, start/end offsets, exact excerpt and digest.
- `memory_fts`: contentless lexical index keyed by chunk ID.
- `memory_vector_index`: SQLite mapping of chunk, embedding namespace and Mem0 vector ID; never trust arbitrary vector-returned text as a verified fact.
- `memory_checkpoints`: user/thread ID, closed message range, source hash, algorithm version and extractive summary.

Mem0 persistence: `data/mercury-mem0/qdrant/` (derived vectors) and `data/mercury-mem0/history.sqlite3` (Mem0 operation history). The existing `data/mercury.sqlite3` preserves all authoritative raw sources. Models are not auto-pulled by the app; install them intentionally in Ollama before starting. Mem0 telemetry is disabled by the adapter.

All source access and recall are account-scoped. Database state is ignored by Git. Model calls, when configured, can send recalled facts to the configured provider; do not store secrets in memory notes.

## Validation

Procedural reflection lessons are a separate long-term memory kind and do not enter personal-fact recall. See [REFLECTION_MEMORY.md](REFLECTION_MEMORY.md) for outcome verification, deduplication, Mem0 indexing, and LATS feedback integration.

Automated tests exercise exact source equality and hashes, budget limits, superseded memory exclusion, account isolation, checkpoint reuse and validation, recall switches, hybrid retrieval, stale vector cleanup, fallback and bounded cold-start latency. The opt-in `MERCURY_TEST_REAL_MEM0=1` test uses actual Mem0, Ollama and Qdrant with synthetic facts. Further production work includes benchmark recall@k, token-aware budgets, encryption-at-rest deployment, user-controlled permanent deletion/retention, and scalable indexing.
