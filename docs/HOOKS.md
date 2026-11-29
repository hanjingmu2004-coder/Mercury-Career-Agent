# Governance lifecycle hooks

The design follows section 9.2 of [Agent Harness Engineering: A Survey](https://openreview.net/pdf/f358711a95aaaf61fdeffd4ef3fc60fba9b8da57.pdf) and the event-oriented [Claude Code hooks model](https://claude.com/resources/articles/how-to-configure-hooks). Governance checks are injected at lifecycle boundaries without embedding policy conditions in the planning algorithm.

## Enforcement points

| Phase | Purpose |
|---|---|
| SessionStart / SessionEnd | Audit authentication lifecycle |
| UserPromptSubmit | Bound and validate user input before reasoning |
| PrePlan / PostPlan | Validate goal, registered actions, DAG size, dependency ordering and evidence bindings |
| ContextLoaded | Check recalled role and memory structure |
| PreCompact / PostCompact | Preserve recent context and audit archival checkpoint |
| ApprovalRequested / PermissionRequest | Record approval request; enforce explicit confirmation at execution |
| PreToolUse | Registered tool, enabled policy, provider availability, typed arguments and account ownership |
| PostToolUse | Verify persisted artifact identity and lineage; enforce untrusted web provenance and no external submission |
| PostToolUseFailure | Record failed execution or verification without raw exception contents |
| PreResponse | Check reply structure and proposed tool contract |
| OnReflection | Audit LATS feedback and replanning |
| PreMemoryWrite | Enforce confirmation for explicit durable note changes |
| HumanCheckpoint | Verify application snapshot and manual submission evidence |
| ToolPolicyChanged | Record per-account tool policy changes |
| Stop | Audit terminal action, turn or plan completion |

## Runtime contract

HookEngine registers trusted Python handlers with a phase, name, operation matcher (glob), priority and mode. Matching hooks run synchronously in deterministic priority/name order. Gates fail closed; an exception never grants authority. Observers record errors without changing the result of an already committed operation. Audit failures at mandatory gates also fail closed. Hooks never grant permissions, run shell commands, accept arbitrary client code, or implicitly approve external actions.

The same Harness.invoke boundary is used by direct console operations, the ToolHub approval flow, agent proposals, sequential workflows and ReWOO. ReWOO also emits plan and reflection events. Existing transactional approval claims and call budgets are retained; hooks complement rather than replace them. Some rejected requests are rejected earlier by schema/authentication/transaction checks and do not reach a hook.

Post-tool verification cannot roll back a side effect committed before validation. Failed writes must be reconciled before retry; the hook audit is not an exactly-once transaction journal. External web search/page results are tagged untrusted and raw retrieved content is omitted from subsequent model history; the user can still inspect receipts in the console. This is a narrow information-flow policy, not a comprehensive prompt-injection classifier.

## Audit

Console → Governance Hooks or GET /api/governance/hooks lists registered handlers and the latest 100 account-scoped decisions. The SQLite hook_audit table retains up to 500 events per account. It records phase, handler, operation, correlation ID, outcome, duration and exception type, never raw arguments, credentials, prompts or results. This is a local audit trail, not a tamper-proof compliance ledger.

Add new trusted rules in mercury/governance/rules.py; tests in tests/test_hooks.py verify ordering, denial before execution, observer failures, account scope and external content isolation.
