# Mercury Harness engineering roadmap — ETCLOVG

Design reference: *Agent Harness Engineering: A Survey*, §2.3, [OpenReview](https://openreview.net/pdf/f358711a95aaaf61fdeffd4ef3fc60fba9b8da57.pdf). ETCLOVG is a research taxonomy, not a formal certification standard.

| Layer | Current baseline | Next milestone |
|---|---|---|
| E — Execution | FastAPI, account-scoped SQLite, fixed-function worker isolation, time/size budgets, plan-scoped capability grants and bounded execution batches | Background workers, restricted OS/container identities and resource quotas for general-purpose execution |
| T — Tooling | MCP-inspired ToolHub, 15 registered tools, JSON Schema discovery, structured receipts, seven Agent Skills-inspired versioned procedures and progressive disclosure | Full MCP transport adapter, more authorized job-source integrations and provider evaluation |
| C — Context | Configurable short/mid/long tiers, Mem0 OSS + Qdrant semantic retrieval, SQLite FTS5 hybrid recall, versioned source memory, exact extractive compression and source-verified checkpoints | Token-aware budgets, permanent deletion/retention and retrieval evaluation |
| L — Lifecycle | Persisted run states, approvals, validation, bounded retries, sequential workflow, ReWOO evidence DAG, LATS-inspired bounded UCT and reflection, revision-checked checkpoints | General model-generated DAG with validated schemas, full LM value function research, crash-safe tool receipts, background execution |
| O — Observability | Account-scoped traces, durations and result IDs, Console Agent Runs | Token/cost metrics, latency/error dashboards, OpenTelemetry integration |
| V — Verification | Schema checks, keyword matching, immutable resume provenance, persisted-output validation, tests | Grounded fact verification, JD coverage assessment, regression datasets and human review |
| G — Governance | Account ownership, same-origin checks, per-tool policy, expiring approvals, budgets, lifecycle HookEngine, fail-closed gates, metadata audit, untrusted web context isolation and manual submission checkpoints | Production identity, durable audit controls, richer information-flow tracking and governance evaluation |

## Delivery stages

1. **Foundation (implemented):** FastAPI API, SQLite, typed tools, original UI integration, account-scoped data.
2. **Single-action agent (implemented):** deterministic intent/record resolution, optional model guidance, proposal/approval, validated tool execution and traces. Model output is never executed as arbitrary code. Resume generation output remains subject to human review.
3. **Multi-step orchestration (implemented):** Console → Career Workflow retains the sequential process; Console → Agent Planning adds ReWOO evidence DAGs for up to three saved jobs and LATS-inspired simulated search/reflection. Each approval checks the expected step and revision. Replanning retains verified evidence. Crash-safe tool receipts are next.
4. **Live providers (next):** connect configured model and authorized job source; benchmark real results without inventing listings; external applications remain user-reviewed.
5. **Evaluation and production hardening (next):** deterministic gold scenarios, task success, provenance, groundedness, failure/recovery, latency, token cost and guardrail metrics. Add a deployment threat model and integration review before exposing the service publicly.

## Run contract

An authenticated request loads a bounded account context. A deterministic planner may propose a typed tool only when record selection is unambiguous. The user approves the stored proposal; the runner claims it transactionally, checks the tool budget, runs the configured tool, verifies persisted result identity and relationships, and records trace events. Failures are recorded and the pending action can be retried within its budget. The current baseline does not guarantee exactly-once recovery across a process crash between a tool write and its final run checkpoint.

External submission is not an executable tool. The user must review the precise resume snapshot and submit on the employer website before confirming the application status.

See [TOOLS.md](TOOLS.md) for the ToolHub implementation and provider setup.
See [PLANNING.md](PLANNING.md) for planner architecture and limitations.
See [HOOKS.md](HOOKS.md) for lifecycle enforcement points and extensibility.
