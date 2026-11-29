# Execution sandbox and scoped capabilities

## Threat model and boundaries

Mercury executes registered Python tools only. The model cannot supply shell commands, arbitrary Python or dynamic worker code. The application capability sandbox combines typed tool contracts, account ownership, approved plan dependencies, provider policy, execution quotas, and an isolated fixed-function worker. This is not a general OS sandbox for running hostile code.

| Execution profile | Boundary |
|---|---|
| Resume matching | Fresh Python subprocess, isolated interpreter flags, minimal environment, temporary working directory, fixed JSON input/output, 5-second timeout, 240 KB input / 120 KB output bound; parent verifies result |
| Local career tools | Trusted service functions, account-scoped SQLite transactions, typed inputs and output verification |
| Configured LLM/search | Existing explicit provider adapter, budgets/timeouts, separate approval |
| Browser preview | Existing isolated Playwright context, read-only navigation and offline contact-field preview |
| Arbitrary scripts / external submission | Not registered or executable |

The worker does not receive database paths, application credentials or arbitrary commands. Its known implementation uses no network or file APIs. Python process isolation is not equivalent to operating-system filesystem/network confinement: a production arbitrary-code sandbox would require an independently configured restricted OS identity/container with explicit filesystem/network policy, resource quotas and process-tree checks. Do not run untrusted plugins in this worker.

## Permissions

One user approval can issue a capability for selected, unattempted local steps of one plan. The UI displays the precise scope and symbolic arguments. The server binds the capability to the account, plan ID, graph hash, plan epoch, profile hash, expiry (1–30 minutes, default 15), exact step IDs and one attempt per step. Issuance replaces the previous active grant for that plan.

Eligible: local job search (only when external job provider is absent), isolated resume match, local draft creation, and template-based resume/guide generation when no external LLM key is configured.

Ineligible: human submission checkpoints, web/browser actions, external job providers, model-based generation when externally configured, generic memory/profile tools, previously attempted steps, and unregistered tools. These still need their ordinary approval flow.

The server consumes each step atomically with the plan claim and verifies the exact resolved arguments again before invoking the tool. Tool policy, availability, evidence dependencies, account access, and the existing 15/minute invocation budget remain authoritative. A grant does not modify the tool registry or grant new account rights. Replanning, cancellation, disabling an included tool, explicit revocation or logout invalidate grants; profile changes and expiry also prevent use. An already running action cannot be rolled back by revocation.

The bounded executor runs at most five consecutive eligible steps per request. It stops at the first ineligible step, failure, expiry, budget or completion. The UI can continue batches under the same grant, without another approval. There is no autonomous external submission and no automatic retry of failed writes.

## API and audit

- GET /api/plans/{plan_id}/grant-preview: eligible scope and current revision.
- POST /api/plans/grant: explicit confirmed step scope.
- POST /api/plans/run-granted: execute server-selected ready steps using a stored grant.
- POST /api/plans/revoke-grant: revoke.

Plan and run traces include grant consumption and authorization source. Governance Hooks records CapabilityGranted, CapabilityUsed and CapabilityRevoked. Console → Agent Planning manages grants; Console → Governance Hooks displays the capability inventory and revocation controls. Existing single-step approval remains available.

Tests cover one-time scope approval, manual submission boundary, expiry, account isolation, revocation, plan revision invalidation, external provider exclusion and the fixed worker calculation.
