# Reflection-to-memory loop

ReWOO and LATS share the existing memory service. Runtime feedback is not a candidate fact. The procedural memory stream is separate from profile facts and confirmed notes, even though both streams use SQLite, FTS5 and the same Mem0/Qdrant index.

## Flow

1. LATS records blocked paths, outcome feedback, or execution failures in the current plan.
2. The plan persists reflections, approved steps and verified evidence. Bounded mid-term recall exposes at most the recent feedback for active plans, labeled procedural advice; model-generated speculative feedback is excluded.
3. After a read result is committed, the OnReflection hook invokes ReflectionMemory.learn. The learner requires a completed step, an owned receipt and a completed run containing verification.passed for that receipt. Failure alone cannot become long-term knowledge.
4. Deterministic rule templates produce concise lessons. The source and observation are committed in one SQLite transaction. The observation includes plan/step/receipt identifiers and a receipt hash. Replaying a hook is idempotent by the account, plan, step and rule key.
5. Long-term lessons are stored as memory_sources.kind=reflection_lesson, indexed with Mem0 infer=False and kind metadata. SQL verifies active account scope, source/chunk hashes and original receipt provenance. Personal-fact recall excludes this kind.
6. New plans and replans retrieve relevant procedural lessons, capped at five and 2500 serialized characters. Validated observations yield bounded tool-priority weights for LATS, never authority. A retrieved lesson is advisory, not proof of causal effectiveness.

| Rule | Promotion criterion |
|---|---|
| fit_review | Verified resume match with observed-fit feedback |
| read_recovery | Verified read success after a recorded failure and more than one attempt |
| policy_recovery | Verified read success after the step was previously blocked |

The source key is objective + tool + rule. Identical experiences accumulate independent observations without duplicating lesson text. Model advice, raw webpages, personal data, and failed writes are not promoted by this learner. Receipt hashes detect corruption; the local DB is not a cryptographic security boundary against an attacker with write access.

## Memory-guided LATS

For each relevant lesson, the tool's prior is capped at 1.0 and starts at 0.5 + 0.1 times verified observation count. The maximum prior across matching lessons is used. The normal reward is 0.85 coverage + 0.15 early assessment, while the memory-adjusted reward is 0.80 coverage + 0.15 early assessment + 0.05 early memory utility. Rollout preferences use the same tool prior. Legal-ready actions, dependencies, tool permissions, retry budgets and human approvals are unchanged. No speculative branch executes actual tools.

## Controls

Console → Memory → Reflection memory shows active lesson count, learning/recall setting, evidence-backed lessons and exclusion. Both long-term and reflection toggles must be enabled. Re-enabling permits bounded recent-plan reconciliation (up to ten plans). Exclusion is sticky and does not delete historical execution evidence. Existing plan guidance is a historical snapshot; replan to refresh it.

GET /api/memory/lessons retrieves lessons; POST /api/memory/lessons/forget requires confirmation. Plan responses expose memoryGuidance and search.memoryPriors. Hook audit records consolidation attempts without raw prompts or tool content.

Tests use a fake Mem0 client, real local SQLite, and synthetic tool failures. Real Ollama/Qdrant remains opt-in.
