# ReWOO planning and LATS reflection

References: [ReWOO](https://arxiv.org/abs/2305.18323) and [LATS](https://proceedings.mlr.press/v235/zhou24r.html).

## Implementation

The local career planner separates plan construction, evidence execution, and solving. Plan construction uses explicitly selected objective and owned records. It compiles typed career actions into an acyclic dependency graph before fetching any new tool observation. Optional model ranking of selected jobs is explicitly enabled by the user; it cannot add tools or change dependencies. Without a configured model, deterministic planning works.

For example, a full plan for a saved job without a master resume:

| Evidence | Action | Inputs |
|---|---|---|
| E1 | resumes/generate | Verified profile |
| E2 | resumes.match | resumeId = E1.resultId, jobId = selected job |
| E3 | resumes/tailor | resumeId = E1.resultId, jobId, depends on E2 |
| E4 | applications | resumeId = E3.resultId, jobId |
| E5 | human.submission | applicationId = E4.resultId |
| E6 | interviews | applicationId = E4.resultId, depends on E5 |

The worker resolves symbolic evidence immediately before each confirmed action, uses the existing Harness and ToolHub, and commits only the verified result ID. The solver returns a completion summary with linked evidence. Every execution requires the exact plan revision and current step. Multiple jobs share the master evidence but get separate tailored resumes and applications. External submission remains a manual checkpoint.

## LATS adaptation

This is a bounded, career-specific implementation inspired by LATS, not a claim of reproducing the paper's benchmark results. The tree is over simulated dependency-respecting action sequences, using UCT selection, expansion, deterministic rollout, value estimation and backpropagation. Each search has 48 iterations (hard cap 64). Reward balances dependency coverage and early assessment/discovery. No actual tool or external application executes during tree search.

Blocked branches produce structured reflection. A verified match score creates an observed-fit reflection. A failed execution records an error type and corrective feedback. The user may request a new search of unfinished steps; previously verified evidence remains unchanged. Optional model reflection generates a short corrective recommendation from the stored feedback; it is advisory and cannot execute tools. This differs from full LATS LM-based value functions and live environment rollout.

Read-only search/match failures can be retried once; failed writes are not blindly retried because the side effect might already have committed. Current process crashes between action execution and checkpoint persistence require manual reconciliation; no exactly-once claim.

Plans and reflection history persist in account-scoped SQLite state and plan metadata is available in bounded mid-term context. Verified read outcomes consolidate into a distinct procedural memory stream, never verified personal facts. New plans/replans use its bounded LATS search priors. See [REFLECTION_MEMORY.md](REFLECTION_MEMORY.md).

## API

- GET /api/plans: list owned plans.
- POST /api/plans: create graph and search order.
- POST /api/plans/execute: approve next step with matching revision.
- POST /api/plans/replan: reflect and search unfinished steps.
- POST /api/plans/cancel: cancel paused plan.

Open Console → Agent Planning, or start a Chat message with `Plan:` (e.g. `Plan: tailor my resume for Engineer`). Chat creates a draft only when the necessary owned records can be resolved, otherwise it links to the selection UI. The existing Career Workflow remains available.
