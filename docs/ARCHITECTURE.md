# Project structure and development conventions

The active application is a single FastAPI service with a static frontend. The seven ETCLOVG layers are Python packages, with shared contracts kept independent of the HTTP layer.

| Directory | Responsibility |
|---|---|
| mercury/api/ | HTTP routes, authentication dependencies and application composition |
| mercury/execution/ | Configuration, persistent storage, transactions, scoped capability broker and fixed-function isolated worker |
| mercury/tooling/ | Career tools, typed registry, external providers and browser adapter |
| mercury/skills/ | Versioned declarative procedures, progressive discovery, validated recipe composition |
| mercury/context/ | Context windows, token budgeting, compaction meta-skill, evidence checkpoints, long/medium/short memory, procedural reflection lessons and Mem0 integration |
| mercury/lifecycle/ | Agent runner, ReWOO planning/evidence, LATS-inspired search and resumable workflow orchestration |
| mercury/observability/ | Trace and run-event recording |
| mercury/verification/ | Output validity, matching and provenance |
| mercury/governance/ | Ownership, approvals, lifecycle hook registry, built-in rules and audit |
| mercury/contracts.py | Shared Pydantic request and tool contracts |
| frontend/ | Active HTML, JavaScript, CSS and product assets |
| scripts/ | Launch and development scripts |
| tests/ | Python regressions and frontend scroll tests |
| docs/ | Architecture and subsystem design documentation |
| legacy/ | Inactive historical implementations, not served or imported by FastAPI |
| data/ | Existing private SQLite and vector storage; never committed |

## Dependency rules

- Compose services in the API application factory. Domain modules do not import FastAPI or the API package.
- Keep cross-layer request contracts in contracts.py, rather than importing HTTP route modules.
- Place tool definitions and adapter code in tooling; register tools through ToolHub and retain governance and verification in all execution paths.
- Keep configuration centralized in execution/config.py. Never put credentials in frontend files or commit them.
- Keep filesystem paths anchored to the project root. The existing database path and static HTTP URLs must stay backward compatible.
- Place new tests alongside existing subsystem tests; use temporary databases and synthetic external providers by default.
- Use snake_case for Python modules, functions and variables, PascalCase for classes, 100-character Black formatting, absolute package imports, and typed Pydantic boundary contracts.

## Commands

Run from the project root:

```powershell
npm run dev
npm run check
npm run test:frontend
npm run test:backend
npm test
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m black mercury tests
.\.venv\Scripts\python.exe -m black --check mercury tests
```

The public URL, API routes, ASGI entry point (mercury.main:app), database location, tool permissions and user records are unchanged by the directory refactor.
