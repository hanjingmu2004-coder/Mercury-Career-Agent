# Mercury Career Agent — v0.13 (FastAPI / ETCLOVG / Mem0 / ToolHub / Planning / Hooks / Sandbox / Skills)

English-only full-stack career workflow with a cinematic Mercury product page and an authenticated, ChatGPT-inspired workspace. Python 3.10+ / FastAPI / SQLite; Node.js 18+ is only a convenience launcher and frontend-test runtime.

## Run locally

```powershell
cd D:\005_programs\Mercury-Career-Agent
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm run dev
```

Open http://localhost:5173. The public product page has a Log in button. Register a local account, then choose Chat or Console. Do not open index.html directly: authentication and storage require the server.

Python-only alternative: `python -m uvicorn mercury.main:app --host 127.0.0.1 --port 5173`. API docs: http://localhost:5173/docs. The launcher also supports `MERCURY_PYTHON` to select a particular Python executable.

Mem0 semantic memory uses local Ollama, `bge-m3:latest` (1024 dimensions), Qdrant embedded local storage and SQLite. Start Ollama and install the configured models before using semantic recall. On this computer the models are already installed. `MERCURY_MEMORY_BACKEND=lexical` disables the vector adapter; the UI explicitly reports fallback or indexing status. See MEMORY.md. `MERCURY_MEMORY_EMBED_MODEL`, `MERCURY_MEMORY_EMBED_DIM`, `MERCURY_MEMORY_LLM_MODEL`, and `MERCURY_OLLAMA_URL` override local defaults.

## Workflow

1. Profile: record verified experience, education and skills.
2. Resume Studio: build a master resume manually or generate it from the profile; tailor to a job, revise into another immutable version, and export text or print to PDF.
3. Job Discovery: import real job descriptions/links, search saved jobs, and calculate transparent keyword overlap against a selected resume. A configured provider adds live discovery.
4. Applications: associate an exact resume version with a job. Review the snapshot, download/print it, open the employer website, and confirm the submission afterward. No automatic external submission occurs.
5. Interview Guides: derive preparation material from the actual application snapshot and job description, even if a revised resume is created later. Generated questions are not verified employer questions.
6. Chat: saved conversation threads; the workflow agent proposes tools for tailoring, application drafts and interview guides when target records are unambiguous. Only a confirmed action executes a proposed tool.
7. Career Workflow: run the career process one checkpoint at a time, resume a paused workflow, and inspect its status. The human submission checkpoint must be confirmed in Applications before the interview guide step unlocks.

## Model API and optional live job provider

Set these in the same terminal before starting the server (do not put keys in frontend files or commit them):

```powershell
$env:MERCURY_LLM_API_KEY = '<your API key>'
$env:MERCURY_LLM_URL = 'https://api.openai.com/v1/chat/completions'
$env:MERCURY_LLM_MODEL = 'gpt-4o-mini'
$env:MERCURY_JOB_SEARCH_URL = '<your provider adapter endpoint>'
$env:MERCURY_JOB_SEARCH_KEY = '<optional provider API key>'
npm run dev
```

The app defaults to local Ollama Qwen3 when no cloud API key is configured. For a cloud Chat Completions-compatible endpoint, setting an LLM key sends relevant user-entered resume/profile/JD/chat content to the configured service for requested generation. Set MERCURY_LLM_PROVIDER=template for deterministic templates. The job adapter receives `q` and `location` query parameters and expects an array or `{results:[...]}` with `title`, `company`, `location`, `description`, `url`. It does not scrape sites or invent jobs. Without it, only saved/imported jobs are searched. A real external ATS submission integration is not included.

## Architecture and data

- `mercury/execution/`: settings, SQLite transactions, accounts and session hashes.
- `mercury/tooling/`: typed career tool registry, model/job provider adapters, web and browser tools.
- `mercury/context/`: bounded context windows, three-tier memory, Mem0 OSS, Qdrant and SQLite FTS5 hybrid retrieval.
- `mercury/lifecycle/`: planning, approval, execution, verification, checkpoints and failure handling.
- `mercury/observability/`: account-scoped run traces.
- `mercury/verification/`: deterministic matching and provenance checks.
- `mercury/governance/`: account scope, approval and input/URL/origin policy.
- `mercury/api/app.py`: FastAPI HTTP adapter; `mercury/contracts.py`: shared Pydantic contracts; `mercury/main.py`: stable ASGI entry point.
- `legacy/`: inactive historical code retained for reference; `npm run dev` launches FastAPI.
- `frontend/platform.js` / `frontend/platform.css`: authenticated Chat and Console.
- `frontend/cinema.js` / `frontend/assets/`: product animation and generated assets.
- `data/mercury.sqlite3`: local persistent SQLite store, ignored by Git. Back up privately; contains sensitive resume and profile data. Existing v0.3 JSON, if present, is not modified or implicitly imported. Single-process local prototype, not a production hosted deployment. Deploying publicly requires HTTPS, production-grade identity and storage, stricter rate limiting and security review.

## Test

```powershell
npm run check
npm test
```

Tests cover product scroll behavior, account isolation, resume lineage, matching, confirmed application records, immutable resume snapshots, guide generation, agent tool approval, and persistence across restarts.

## Harness roadmap

See [HARNESS.md](docs/HARNESS.md) for the seven-layer requirements, implementation status and next phases.
See [MEMORY.md](docs/MEMORY.md) for database selection, three-tier architecture, compression and provenance design.
See [TOOLS.md](docs/TOOLS.md) for MCP-inspired tool discovery, web search, offline browser form previews, permissions, and setup.
See [ARCHITECTURE.md](docs/ARCHITECTURE.md) for module boundaries and development conventions.
See [PLANNING.md](docs/PLANNING.md) for ReWOO evidence dependencies and LATS-inspired reflection.
See [HOOKS.md](docs/HOOKS.md) for lifecycle enforcement, hook registration and audit.
See [REFLECTION_MEMORY.md](docs/REFLECTION_MEMORY.md) for the reflection-to-memory learning loop.
See [EXECUTION_SANDBOX.md](docs/EXECUTION_SANDBOX.md) for sandbox profiles, scoped permissions and execution boundaries.
See [SKILLS.md](docs/SKILLS.md) for skill discovery, packaging, composition and permissions.
See [CONTEXT_COMPACTION.md](docs/CONTEXT_COMPACTION.md) for token budgets and evidence-preserving compression.
See [PROVIDERS.md](docs/PROVIDERS.md) for real local database and Ollama/cloud model API setup.
See [WEB_SEARCH.md](docs/WEB_SEARCH.md) for OpenAI live web research with citations, separate from private memory.
