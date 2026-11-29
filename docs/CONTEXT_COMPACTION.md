# Context compaction (ETCLOVG-C)

Mercury combines existing Mem0 hybrid exact-excerpt retrieval, progressive skill disclosure, ReWOO evidence references, and deterministic token-budget packing. The compaction meta-skill is internal and cannot grant tools or execute arbitrary instructions.

## Global model budget

The model window is configurable using MERCURY_CONTEXT_WINDOW, MERCURY_OUTPUT_TOKENS and MERCURY_CONTEXT_MARGIN (default 32768, 3500, 1024). The usable input limit is window minus output reserve minus framing safety margin. Every actual configured ModelAdapter request is checked before provider I/O; generation requests containing large required documents fail with 413 rather than truncating the resume, JD or profile.

The default offline counter uses UTF-8 byte length plus conservative message framing. It intentionally overestimates common byte-based tokenization and is not a provider-exact token count; the configured window must match the provider model. Set MERCURY_CONTEXT_TOKENIZER_PATH to a matching local tokenizer.json (with the optional tokenizers package installed) to count actual text tokens using that tokenizer. Chat framing is still estimated with a safety margin. A malformed configured tokenizer fails closed. No tokenizer downloads, additional compression LLM, or LLMLingua model are executed.

## Packing

1. Discovery exposes skill metadata; a known proposal loads only its selected skill and corresponding local tool schema. Other full skill instructions are not carried forward.
2. MemoryService returns exact whole recent messages (or source-linked tool references), not string suffixes. Mid-term archive and long-term factual recall retain source hashes and offsets.
3. ContextCompactor preserves all system messages, the exact current user request, core recalled profile facts, and the active plan linked to this conversation. A plan checkpoint contains its exact goal, revision, status, pending step IDs, next-step parameters, completed evidence IDs and skill pins. Evidence ownership and type are checked before injecting the checkpoint.
4. Optional complete units are considered in priority order: other active plans, interleaved recent history and ranked long-term facts, workflow/application/resume/job metadata, archived excerpts. Recalled history is verified against the original message index and hash. No arbitrary text is rewritten.
5. If the candidate input exceeds 75% of usable input, the internal context-compaction skill activates via PreCompact. The packer targets 70% of usable input, or the mandatory input size if larger. If mandatory input exceeds the hard limit, the request is rejected. PostCompact fires after successful checkpoint persistence. The same hard budget applies to other model requests, including generation and planning, but they do not receive chat-history packing.

## Checkpoints and recovery

SQLite context_snapshots retains the latest 100 assemblies per account. Each stores a combined stats/checkpoint digest, selected plan snapshots, original thread prefix hash/count, selected history indices/hashes, archive offsets, fact IDs/revisions/hashes, and meta-skill version/digest when activated. The original database records remain authoritative and context packing does not change a plan, permissions, or approved arguments.

GET /api/context/checkpoints lists the latest 30 integrity-checked assemblies for the signed-in account. GET /api/context/evidence/{result_id} retrieves an owned original record explicitly; external search/page receipts remain labeled untrusted and are not automatically injected into model history. Long-term exact source records remain available via the existing memory/source endpoint; original conversation turns remain in thread storage.
GET /api/context/checkpoints/{snapshot_id}/history/{index} rehydrates any original turn within the checkpoint's verified original thread prefix, including omitted turns.

Console → Memory → Context compaction exposes the estimated before/after input, reduction, omitted units and structured checkpoint, with an evidence lookup. Agent Runs includes context.packed; Governance Hooks records context.pack events.

The reported before/after numbers compare the candidate context after per-tier memory retrieval with the final packed prompt, not all historical storage. Omitted history is tracked separately. This is extractive, reproducible compression, not a claim of lossless recall or semantic preservation of every historical constraint. Important persistent constraints should be saved as verified facts or a current plan goal; current requests are never truncated.
