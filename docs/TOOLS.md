# Mercury Tooling & Governance v0.7

The FastAPI ToolHub follows MCP tool discovery, JSON Schema contracts, structured results and human approval principles. It is an internal HTTP gateway, not a complete MCP protocol server or arbitrary remote MCP client.

## Tool catalog

| Category | Tools | Behavior |
|---|---|---|
| Web | `web.search`, `web.page.read` | Configured search provider and bounded recruitment-page text extraction |
| Browser | `web.form.prepare`, `web.form.fill` | Version-bound application draft and isolated browser review preview |
| Career | `jobs.search`, `resumes.generate`, `resumes.tailor`, `resumes.match`, `applications`, `interviews` | Search, matching, resume versioning, application and interview preparation |
| Memory | `memory.recall` | Source-verified career facts from the configured memory system |
| Data | `profile.read`, `resumes.list`, `jobs.list`, `applications.list` | Account-scoped profile and record discovery |

## Configure optional providers

In the same PowerShell session used to run `npm run dev`:

```powershell
$env:MERCURY_WEB_SEARCH_KEY = '<your Brave Search API key>'
$env:MERCURY_BROWSER_FILL_ENABLED = 'true'
.\.venv\Scripts\python.exe -m pip install -r requirements-browser.txt
npm run dev
```

The search adapter uses Brave Search-compatible results. Only the approved query is sent to the search provider; profile details are not appended automatically. The browser preview uses installed Microsoft Edge via Playwright. It is disabled by default. Default permitted recruitment hosts are `boards.greenhouse.io`, `job-boards.greenhouse.io`, `jobs.lever.co` and `jobs.ashbyhq.com`. `MERCURY_WEB_HOSTS` configures the exact allowed HTTPS hostnames (comma-separated). Only explicitly trusted recruitment sites should be configured.

In Console → Tools & Permissions, select a tool, inspect its schema, enter arguments and review the approval. Web search and page read also have dedicated inputs. Application forms are prepared against an existing draft and exact resume version. Fill opens a fresh visible browser, disables JavaScript, and switches offline before entering user-approved contact fields. It reports unresolved fields rather than guessing. Dynamic forms may not render. The preview expires after three minutes and cannot submit or upload files. Submit manually on the employer's normal website and then confirm the application status in Mercury.

## API and governance

- `GET /api/tools/list`: list available tools, input/output schemas, annotations, availability and account permission.
- `POST /api/tools/prepare`: validate typed arguments and issue an account-scoped, ten-minute approval.
- `POST /api/tools/call`: execute the approved immutable arguments once and return structured content and a receipt.
- `POST /api/tools/policy`: enable or disable a registered tool for the current account.
- Existing agent execution uses the same registry and policy; the planner receives enabled local-tool descriptions. External web actions require explicit intent and approval. Direct career UI actions are user initiated.
- Tool invocations share a per-account 15/minute budget and agent runs have their own step budget. Tool execution and results remain visible in run traces. External content is untrusted data, not instructions; arbitrary scripts and automatic external submission are excluded.

Tests use synthetic provider responses and a mocked browser adapter. Real web search requires valid provider credentials, and browser previews require a local Playwright installation. No live application is submitted by the test suite.

Reference: https://modelcontextprotocol.io/specification/2025-11-25/server/tools
